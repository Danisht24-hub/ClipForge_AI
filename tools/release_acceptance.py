"""Run a local, real Creator Studio test in a disposable separate workspace.

No OAuth or upload API calls. Requires a lawfully supplied 20–180-second video
with speech; the sample, transcript, and renders are removed after the test.
A failed worker may leave a private diagnostic log. A timed-out worker is not silently killed.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

# Bundled QA script: run from the extracted candidate folder.
ROOT=Path(__file__).resolve().parents[1]
if not (ROOT/'SHA256_MANIFEST.json').is_file() or not (ROOT/'CLIPFORGE_LOCAL_ONLY.txt').is_file():
    raise SystemExit('Use a clean extracted desktop candidate folder.')
sys.path.insert(0,str(ROOT))
from pipeline.workspace_setup import provision
from pipeline.workspace_auth import no_links
from pipeline.channel_profiles import create_profile
from pipeline.privacy_consent import acknowledge
from pipeline.release_guard import restricted,model_cache
from pipeline.creator_jobs import CreatorJobs,read_json
from pipeline.application_lock import ApplicationLock,resource_path
import yaml

def check(cond,msg):
    if not cond:raise ValueError(msg)

def video_probe(p):
    r=subprocess.run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(p)],capture_output=True,text=True,check=True,timeout=30)
    return json.loads(r.stdout)

def select_video():
    import tkinter as tk
    from tkinter import filedialog,messagebox
    win=tk.Tk();win.withdraw()
    try:
        if not messagebox.askyesno('ClipForge acceptance test','Select an original or lawfully supplied video (20–180 seconds, spoken audio). This will process it in a temporary local workspace and never upload it. Continue?',parent=win):return None
        choice=filedialog.askopenfilename(parent=win,title='Select a short video with speech',filetypes=[('Video','*.mp4 *.mkv *.mov *.webm'),('All files','*.*')])
        return Path(choice) if choice else None
    finally:win.destroy()

def input_check(p):
    p=no_links(p)
    check(p.is_file() and p.suffix.lower() in ('.mp4','.mkv','.mov','.webm'),'Select a supported local video.')
    d=video_probe(p)
    duration=float(d['format']['duration'])
    check(20<=duration<=180,'Use a 20–180 second video with clear speech.')
    kinds={s.get('codec_type') for s in d['streams']}
    check({'audio','video'}<=kinds,'Video must contain audio and video.')
    return p,duration

@contextmanager
def workdir(path):
    old=Path.cwd();old_env=os.environ.get('PYTHONPATH')
    os.chdir(path);os.environ['PYTHONPATH']=str(path)
    try:yield
    finally:
        os.chdir(old)
        if old_env is None:os.environ.pop('PYTHONPATH',None)
        else:os.environ['PYTHONPATH']=old_env

def test_render(video,report):
    check(restricted(ROOT) and not (ROOT/'workspace.account.json').exists(),'Run from an extracted clean desktop candidate, never an account workspace.')
    video,duration=input_check(video)
    # Probe the same account-shared lock used by the actual Creator worker.
    # Only a short acquisition; never hold it across the child process.
    lock=ApplicationLock(resource_path())
    if not lock.acquire():
        report['shared_processing']='busy'
        raise ValueError('Shared processing engine busy. Stop all live ClipForge workers, then retry.')
    lock.release()
    report['shared_processing']='available'
    # No downloads during this test; setup must already have cached small.
    from faster_whisper.utils import download_model
    download_model('small',cache_dir=str(model_cache()),local_files_only=True)
    report['model_cache']='present'
    # Explicit directory beside installed candidate so disk and isolation match
    # normal usage; preserve private input only if a worker is still running.
    folder=Path(tempfile.mkdtemp(prefix='clipforge-acceptance-',dir=ROOT.parent))
    worker=None
    try:
        parent=folder/'accounts';parent.mkdir()
        import secrets
        workspace=provision(ROOT,parent,'acceptance',secrets.token_urlsafe(24),'UTC')
        template=yaml.safe_load((workspace/'config.example.yaml').read_text(encoding='utf-8'))
        create_profile(workspace,'localtest','UC'+'a'*22,template,require_consent=True,portable_paths=True)
        cfgpath=workspace/'data/profiles/localtest/config.yaml'
        cfg=yaml.safe_load(cfgpath.read_text(encoding='utf-8'));acknowledge(cfg)
        cfg['transcription'].update(model='small',device='cpu',compute_type='int8',language='auto')
        cfg['video'].update(encoder='libx264',fallback_encoder='libx264')
        cfg['publishing'].update(enabled=False,auto_approve=False,auto_upload=False)
        cfgpath.write_text(yaml.safe_dump(cfg,sort_keys=False),encoding='utf-8')
        with workdir(workspace):
            jobs=CreatorJobs(workspace,cfgpath);jobs.raw.mkdir(parents=True,exist_ok=True)
            local=jobs.raw/('acceptance_input'+video.suffix.lower());shutil.copy2(video,local)
            print('Starting real local CPU transcription, highlight selection, captions and rendering. No network uploads.',flush=True)
            jid=jobs.submit({'source_type':'local','local':local.name,'authorized':'yes','local_origin':'yes',
                             'category':'general','layout':'blurred_background','max_clips':'1',
                             'min_duration':'15','max_duration':'45','queue':'no'})
            worker=jobs.processes[jid];deadline=time.monotonic()+1800
            while worker.poll() is None and time.monotonic()<deadline:
                time.sleep(3)
            if worker.poll() is None:
                (jobs.job(jid)/'cancel.requested').touch()
                try:worker.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    print('Render is still stopping; retained its private temporary folder:',folder)
                    raise TimeoutError('Creator worker did not finish.')
            status=read_json(jobs.job(jid)/'state.json')
            report['creator_worker_exit_success']=worker.returncode==0
            report['transcript_segments']=0
            trans=jobs.job(jid)/'transcripts'/'input.json'
            if trans.is_file():
                report['transcript_segments']=len(read_json(trans).get('segments',[]))
            if worker.returncode!=0:
                # Preserve the exact local failure for troubleshooting, without
                # retaining the input video, generated clips or transcript files.
                # The log can contain local paths or sample speech; do not
                # automatically send it to any remote service.
                report['creator_worker_status']=status.get('status','unknown')
                report['worker_exit_code']=worker.returncode
                error=str(status.get('error','No error recorded'))
                for base in (str(workspace),str(folder),str(ROOT),str(video.parent)):
                    if base:error=error.replace(base,'[local path]')
                report['worker_error']='Shared processing engine busy' if 'Shared processing engine is busy' in error else 'See private local diagnostic log'
                log=jobs.job(jid)/'worker.log'
                if log.is_file():
                    import uuid
                    diagnostic=ROOT/('creator-acceptance-error-'+uuid.uuid4().hex[:8]+'.log')
                    shutil.copyfile(log,diagnostic)
                    report['local_diagnostic_file']=diagnostic.name
                check(False,'Creator worker failed; review the worker_error field and local diagnostic log.')
            check(report['transcript_segments']>0,'No recognized speech; choose a clearer sample.')
            clips=status.get('clips',[])
            check(bool(clips),'No highlight passed normal clip selection; use a more engaging speech sample.')
            for i in range(len(clips)):
                rendered=jobs.preview(jid,i)
                result=video_probe(rendered)
                kinds={s.get('codec_type') for s in result['streams']}
                check({'video','audio'}<=kinds,'Rendered clip missing media streams.')
                v=next(s for s in result['streams'] if s.get('codec_type')=='video')
                check(v['height']>v['width'],'Rendered clip is not vertical.')
                check(float(result['format']['duration'])>0,'Rendered clip is empty.')
                subprocess.run(['ffmpeg','-nostdin','-v','error','-i',str(rendered),'-f','null','-'],check=True,timeout=120,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            report.update(clips_rendered=len(clips),vertical_audio_video='passed',decode='passed',real_creator_pipeline='passed')
    finally:
        if worker is None or worker.poll() is not None:shutil.rmtree(folder,ignore_errors=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--video',type=Path);p.add_argument('--confirm-rights',action='store_true');a=p.parse_args()
    report={'version':'2.0.6-desktop-acceptance','real_creator_pipeline':'not_tested','live_oauth_or_upload_tested':False,'public_release_ready':False,'platform':sys.platform}
    try:
        if a.video:
            check(a.confirm_rights,'Use --confirm-rights only for a video you have permission to process.')
            video=a.video
        else:
            video=select_video()
        if video is None:print('Test cancelled.');return 2
        test_render(video,report)
    except Exception as e:
        report['result']='failed';report['error_type']=type(e).__name__
        # Known local acceptance conditions are safe. Avoid printing raw paths or
        # arbitrary exception contents from runtime/model/API libraries.
        if type(e) is ValueError and len(str(e))<150 and not any(x in str(e) for x in ('/', '\\','http')):report['reason']=str(e)
        print(json.dumps(report,indent=2));return 1
    report['result']='passed';print(json.dumps(report,indent=2));return 0

if __name__=='__main__':raise SystemExit(main())
