"""Creator jobs use isolated workspaces and a single local worker, not the automation queue."""
import json
import hashlib
import time
import os
import re
import shutil
import subprocess
import sys
import uuid
import threading
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
import yaml
from pipeline.application_lock import ApplicationLock
from pipeline.creator_settings import normalize,apply_settings

MEDIA={'.mp4','.mkv','.mov','.webm'}
AUDIO={'.mp3','.wav','.m4a','.ogg','.flac'}
IMAGES={'.png','.jpg','.jpeg'}
ID=re.compile(r'[0-9a-f]{32}\Z')

def youtube_url(value):
    p=urlsplit(value.strip()); host=p.hostname
    if p.scheme!='https' or p.username or p.password or p.port is not None: raise ValueError('Use HTTPS YouTube video URL')
    if host=='youtu.be': v=p.path.strip('/')
    elif host in ('youtube.com','www.youtube.com','m.youtube.com'):
        v=parse_qs(p.query).get('v',[''])[0] if p.path=='/watch' else p.path.split('/')[-1] if p.path.startswith(('/shorts/','/live/')) else ''
    else: v=''
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}',v): raise ValueError('Only individual YouTube videos are supported')
    return 'https://www.youtube.com/watch?v='+v

def write_json(path,obj):
    temp=path.with_suffix('.tmp'); temp.write_text(json.dumps(obj,indent=2,ensure_ascii=False),encoding='utf-8'); temp.replace(path)

def read_json(path): return json.loads(path.read_text(encoding='utf-8'))

def scoped(base,name,extensions):
    path=(base/name).resolve()
    if not path.is_relative_to(base.resolve()) or not path.is_file() or path.suffix.lower() not in extensions: raise ValueError('File is unavailable or outside the permitted directory')
    return path

class CreatorJobs:
    def __init__(self,root,config_path):
        self.root=Path(root).resolve(); self.config_path=Path(config_path).resolve()
        # Scope workspace and assets by channel profile (never share credentials).
        self.config_hash=hashlib.sha256(self.config_path.read_bytes()).hexdigest()
        self.config=yaml.safe_load(self.config_path.read_text(encoding='utf-8-sig'))
        from pipeline.channel_lifecycle import local_path
        self.raw=local_path(self.root,self.config.get('paths',{}).get('raw','data/raw'))
        profile=str(self.config.get('publishing',{}).get('channel_id','default'))
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',profile): raise ValueError('Invalid channel profile')
        self.base=self.root/'data'/'creator_jobs'/profile; self.assets=self.root/'data'/'creator_assets'/profile
        self.base.mkdir(parents=True,exist_ok=True)
        for name in ('music','outros','brands','sfx'): (self.assets/name).mkdir(parents=True,exist_ok=True)
        from pipeline.music_library import seed
        seed(self.root, self.assets/'music')
        from pipeline.sfx_library import seed as seed_sfx
        seed_sfx(self.root, self.assets/'sfx')
        self.clips=local_path(self.root,self.config.get('pipeline',{}).get('paths',{}).get('clips','output/clips'))/'creator'
        self.lock=self.root/'data'/'creator_jobs'/'creator.lock'; self.processes={}; self.submit_lock=threading.RLock()
    def job(self,jid):
        if not ID.fullmatch(jid): raise ValueError('Invalid job ID')
        path=self.base/jid
        if not path.is_dir() or not path.resolve().is_relative_to(self.base.resolve()): raise ValueError('Job unavailable')
        return path
    def choices(self,base,ext):
        return sorted(str(p.relative_to(base)).replace('\\','/') for p in base.rglob('*') if p.is_file() and p.suffix.lower() in ext and p.resolve().is_relative_to(base.resolve()))[:200]
    def list(self):
        result=[]
        for path in sorted(self.base.glob('*/state.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:50]:
            try:
                state=read_json(path); spec=read_json(path.parent/'job.json')
                proc=self.processes.get(path.parent.name)
                if proc is not None and proc.poll() is not None and state['status'] in ('pending','running'):
                    state.update(status='failed',error='Worker exited before recording a result'); write_json(path,state)
                if proc is not None and proc.poll() is not None:
                    from pipeline.process_containment import close_process_job
                    try: close_process_job(proc)
                    except OSError: pass
                    self.processes.pop(path.parent.name, None)
                if proc is None and state['status'] in ('pending','running') and time.time()-path.stat().st_mtime>30:
                    guard=ApplicationLock(self.lock)
                    if guard.acquire():
                        try:
                            latest=read_json(path)
                            if latest['status'] in ('pending','running'):
                                latest.update(status='failed',error='No active worker; submit a new job to regenerate.')
                                write_json(path,latest)
                            state=latest
                        finally: guard.release()
                result.append(dict(state,id=path.parent.name,settings=spec['settings'],name=spec['name']))
            except (OSError,ValueError,KeyError): continue
        return result
    def launch_worker(self,work,jid):
        env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        options={'creationflags':subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=='nt' else {'start_new_session':True}
        with (work/'worker.log').open('ab') as log:
            proc=subprocess.Popen([sys.executable,'-u','-m','pipeline.creator_jobs','--config',str(self.config_path),'--job',jid],cwd=self.root,stdout=log,stderr=subprocess.STDOUT,env=env,**options)
        from pipeline.process_containment import attach_process
        attach_process(proc)
        return proc
    def submit(self,raw,upload=None):
        with self.submit_lock:
            return self._submit(raw,upload)
    def _submit(self,raw,upload=None):
        from pipeline.privacy_consent import require
        require(self.config)
        if any(p.poll() is None and read_json(self.job(jid)/'state.json')['status'] in ('pending','running') for jid,p in self.processes.items()): raise ValueError('Another creator job is running.')
        if raw.get('authorized')!='yes': raise ValueError('Confirm rights to process and reuse the input and any music/branding.')
        if hashlib.sha256(self.config_path.read_bytes()).hexdigest()!=self.config_hash: raise ValueError('Configuration changed; restart dashboard before submitting.')
        # Do not launch custom GPU work while the autonomous orchestrator holds its lock.
        from pipeline.channel_lifecycle import local_path
        orch=ApplicationLock(local_path(self.root,self.config.get('orchestrator',{}).get('instance_lock','database/orchestrator.lock')))
        if not orch.acquire(): raise ValueError('Stop the autonomous orchestrator before starting a custom render.')
        orch.release()
        guard=ApplicationLock(self.lock)
        if not guard.acquire(): raise ValueError('Another creator job is running.')
        work=None; launched=False
        try:
            from pipeline.local_source_policy import local_only, require_remote, receipt, verify_input
            restricted=local_only(self.config)
            kind=raw.get('source_type','local'); parent=None; local=None; url=None
            if kind=='youtube': require_remote(self.config)
            if restricted and kind in ('local','upload') and raw.get('local_origin')!='yes':
                raise ValueError('Confirm the video was lawfully supplied as a local file, not acquired through unauthorized platform downloading.')
            if kind=='local': local=scoped(self.raw,raw.get('local',''),MEDIA); name=local.name
            elif kind=='youtube': url=youtube_url(raw.get('url','')); name=url.split('=')[-1]
            elif kind=='upload' and upload is not None and upload.filename:
                name=Path(upload.filename.replace('\\','/')).name
                if Path(name).suffix.lower() not in MEDIA: raise ValueError('Unsupported video extension')
            elif kind=='regenerate':
                parent=self.job(raw.get('parent','')); old=read_json(parent/'job.json'); name=old['name']; url=old.get('url'); local=scoped(parent,'input'+old['input_suffix'],MEDIA)
            else: raise ValueError('Select a video source')
            with_receipt=restricted or (parent is not None and old.get('local_source_receipt') is not None) or (kind in ('local','upload') and raw.get('local_origin')=='yes')
            if with_receipt and parent:
                if url: raise ValueError('A local file receipt cannot authorize a remote source.')
                verify_input(local,old.get('local_source_receipt'))
            manual=None
            if 'manual_start' in raw or 'manual_end' in raw:
                if parent is None: raise ValueError('Manual editing requires a completed source job')
                from pipeline.creator_edit import validated_edit
                manual=validated_edit(self,parent,raw)
            settings=normalize(raw,name)
            if raw.get('layout','auto')=='auto' and settings['layout']=='gaming_split':
                settings['layout']='blurred_background'; settings.pop('facecam',None); settings.pop('auto_facecam',None)
            if manual:
                settings['max_clips']=1
            if settings.get('music')=='auto':
                choices=self.choices(self.assets/'music',AUDIO); preferred=[x for x in choices if settings['category'] in x.lower() or (settings['category']=='podcast' and any(y in x.lower() for y in ('calm','piano','emotional')))]
                settings['music']=(preferred or choices or [''])[0]
                if not settings['music']: settings['asset_note']='Automatic music skipped: library is empty.'
            if settings.get('music'): settings['music']=str(scoped(self.assets/'music',settings['music'],AUDIO))
            if settings.get('outro'): settings['outro']=str(scoped(self.assets/'outros',settings['outro'],MEDIA))
            if settings.get('brand'): settings['brand']=str(scoped(self.assets/'brands',settings['brand'],{'.json'}))
            jid=uuid.uuid4().hex; work=self.base/jid; work.mkdir()
            suffix=local.suffix.lower() if local else Path(name).suffix.lower() if kind=='upload' else '.mp4'
            if with_receipt:
                # Reject empty inputs and reserve room for the isolated working copy.
                from pipeline.storage_planning import headroom
                if local: size=local.stat().st_size
                else:
                    upload.file.seek(0,2); size=upload.file.tell(); upload.file.seek(0)
                if not 0<size<=shutil.disk_usage(work).free-64*1024**2 or size>headroom(self.config):
                    work.rmdir(); raise ValueError('Input is empty or insufficient protected storage for import.')
            if local: shutil.copy2(local,work/('input'+suffix))
            elif kind=='upload':
                with (work/('input'+suffix)).open('wb') as f: shutil.copyfileobj(upload.file,f,1024*1024)
            if parent:
                # Reuse audio/transcript only for an unchanged copied input and identical transcription settings.
                if old.get('transcription')==self.config.get('transcription'):
                    for folder in ('audio','transcripts','visual_cache'):
                        if (parent/folder).is_dir(): shutil.copytree(parent/folder,work/folder)
            spec=dict(name=name,url=url,input_suffix=suffix,settings=settings,config_hash=self.config_hash,auto_category=raw.get('category','auto')=='auto',auto_layout=raw.get('layout','auto')=='auto',transcription=self.config.get('transcription'),queue=(raw.get('queue')=='yes' and manual is None),parent=parent.name if parent else None,manual=manual)
            if with_receipt:
                spec['local_source_receipt']=old['local_source_receipt'] if parent else receipt(work/('input'+suffix))
                verify_input(work/('input'+suffix),spec['local_source_receipt'])
                expected=raw.get('expected_input_hash')
                if expected is not None and (kind!='local' or expected!=spec['local_source_receipt']['sha256']):
                    raise ValueError('Authorized inbox file changed during import.')
            write_json(work/'job.json',spec); write_json(work/'state.json',{'status':'pending','clips':[]})
            # Worker acquires the same lock after this request releases it.
            try:
                p=self.launch_worker(work,jid)
            except OSError:
                write_json(work/'state.json',{'status':'failed','clips':[],'error':'Worker could not start'})
                raise
            launched=True
            self.processes[jid]=p
            return jid
        except BaseException:
            if work is not None and work.is_dir() and not launched and not (work/'state.json').exists():
                shutil.rmtree(work)
            raise
        finally: guard.release()
    def preview(self,jid,index):
        state=read_json(self.job(jid)/'state.json');
        if not 0<=index<len(state['clips']): raise ValueError('Invalid clip index')
        item=state['clips'][index]; p=Path(item['video']).resolve()
        if not p.is_file() or p.suffix.lower()!='.mp4' or not p.is_relative_to((self.clips/jid).resolve()): raise ValueError('Preview unavailable')
        return p

def run_job(config_path,jid):
    jobs=CreatorJobs(Path.cwd(),config_path); work=jobs.job(jid); spec=read_json(work/'job.json'); state=work/'state.json'
    try:
        from pipeline.privacy_consent import require
        require(jobs.config)
        # Worker can be launched before the request releases the lock.
        if spec.get('config_hash')!=jobs.config_hash: raise ValueError('Configuration changed since submission')
        lock=ApplicationLock(jobs.lock)
        for _ in range(50):
            if lock.acquire(): break
            time.sleep(.1)
        else: raise RuntimeError('Another creator job holds the lock')
        try:
            from pipeline.channel_lifecycle import local_path
            orch=ApplicationLock(local_path(jobs.root,jobs.config.get('orchestrator',{}).get('instance_lock','database/orchestrator.lock')))
            if not orch.acquire(): raise RuntimeError('Autonomous orchestrator is running')
            resource=ApplicationLock(jobs.root/'data'/'shared_processing.lock')
            try:
                if not resource.acquire(): raise RuntimeError('Shared processing engine is busy; retry when it is idle')
                write_json(state,{'status':'running','clips':[]})
                from pipeline.creator_edit import Cancelled
                if not spec['queue'] and (work/'cancel.requested').exists(): raise Cancelled('Cancelled before preparing source')
                path=work/('input'+spec['input_suffix']); url=spec.get('url')
                from pipeline.local_source_policy import local_only, require_remote, verify_input
                if url: require_remote(jobs.config)
                if local_only(jobs.config) or spec.get('local_source_receipt') is not None:
                    if url: raise ValueError('A local file receipt cannot authorize a remote source.')
                    verify_input(path,spec.get('local_source_receipt'))
                if not path.is_file() and url:
                    import yt_dlp
                    with yt_dlp.YoutubeDL({'quiet':True,'skip_download':True,'noplaylist':True}) as ydl: info=ydl.extract_info(url,download=False)
                    if info.get('id')!=url.split('=')[-1] or info.get('availability') not in ('public','unlisted') or info.get('is_live') or info.get('live_status') in ('is_live','is_upcoming','post_live') or not 0<float(info.get('duration') or 0)<=14400: raise ValueError('Video unavailable, restricted, live, or too long')
                    if spec.get('auto_category') and spec['settings']['category']=='general':
                        from pipeline.creator_settings import infer_category, DEFAULTS
                        category=infer_category(info.get('title') or '')
                        spec['settings']['category']=category
                        if spec.get('auto_layout'):
                            spec['settings']['layout']='blurred_background' if category=='gaming' else DEFAULTS[category]
                        write_json(work/'job.json',spec)
                    from pipeline.video_ingestion import VideoIngestion
                    settings=dict(jobs.config.get('ingestion',{}),download_directory=str(work/'download'))
                    downloaded,download_info=VideoIngestion(settings).download(url); downloaded=Path(downloaded)
                    if download_info.get('id')!=info.get('id'): raise ValueError('Downloaded video identity differs')
                    if downloaded.suffix.lower()=='.mp4': shutil.copy2(downloaded,path)
                    else:
                        from pipeline.process_containment import ffmpeg_timeout
                        tx_timeout=ffmpeg_timeout(duration_seconds=info.get('duration'),media_path=downloaded,factor=1.5,overhead=900,min_seconds=1800,max_seconds=18000)
                        subprocess.run(['ffmpeg','-nostdin','-y','-i',str(downloaded),'-c:v','libx264','-c:a','aac',str(path)],check=True,timeout=tx_timeout)
                if not path.is_file(): raise ValueError('Input not found')
                from pipeline.creative_editor import probe_duration
                if not 0<probe_duration(path)<=14400: raise ValueError('Maximum input duration is four hours')
                from main import ClipForgeAI
                from pipeline.creator_edit import VERSION,check_cancel
                app=ClipForgeAI(config_path); s=spec['settings']; apply_settings(app.config,s)
                app.version=VERSION
                if local_only(jobs.config) or spec.get('local_source_receipt') is not None:
                    from pipeline.storage_planning import require_downstream
                    require_downstream(jobs.config,probe_duration(path),s['max_clips'])
                    app.config['_local_source_receipt']=spec['local_source_receipt']
                if not spec['queue']:
                    app.config['_creator_cancel_marker']=str(work/'cancel.requested')
                    check_cancel(app.config)
                app.config.setdefault('visual_analysis',{})['_creator_cache']=str(work/'visual_cache'/'features.json')
                if spec.get('manual'):
                    app.config['_creator_manual']=spec['manual']
                    app.config.setdefault('quality',{}).update(min_highlight_score=0,min_clip_duration=1,max_clip_duration=120)
                    app.pipeline_config['reuse_transcript']=True
                    app.pipeline_config['reuse_audio']=True

                if s.get('brand') and not s.get('outro'):
                    from pipeline.creator_brand import build_outro
                    s['outro']=str(build_outro(Path(s['brand']),work,app.config['video']))
                app.config.setdefault('publishing',{}).update(enabled=spec['queue'],auto_approve=False,auto_upload=False)
                app.paths={key:str(work/key) for key in ('audio','transcripts','highlights','metadata')}; app.paths['clips']=str(jobs.clips/jid)
                # Always rescore highlights; regenerate can reuse only the copied audio/transcript.
                app.pipeline_config['reuse_highlights']=False
                report=app.run(path,detector_version='v3',max_clips=s['max_clips'],force=False,category=s['category'],source_url=url)
                write_json(state,{'status':report['status'],'clips':report['clips'],'queue':report.get('publishing_queue',{})})
            finally: resource.release(); orch.release()
        finally: lock.release()
    except Exception as exc:
        from pipeline.creator_edit import Cancelled
        if isinstance(exc,Cancelled):
            write_json(state,{'status':'cancelled','clips':[],'error':str(exc)}); return
        write_json(state,{'status':'failed','clips':[],'error':str(exc)[:500]}); raise

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('--config',required=True); p.add_argument('--job',required=True); a=p.parse_args(); run_job(a.config,a.job)
