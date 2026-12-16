"""Guarded local-file inbox. No remote downloads, automatic approval or publishing.

Run from a stopped local-file workspace. Explicitly authorize each original file.
A claim is durable before submission; ambiguous/failed claims require review.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline.workspace_auth import inside, no_links
from pipeline.local_source_policy import digest, receipt, valid
from pipeline.application_lock import ApplicationLock
from pipeline import channel_lifecycle as cl
from pipeline.privacy_consent import require

MEDIA={'.mp4','.mkv','.mov','.webm'}


def input_file(root, raw, filename):
    if not isinstance(filename,str) or Path(filename).name!=filename or '/' in filename or '\\' in filename or ':' in filename:
        raise ValueError('Choose a filename directly inside this profile’s raw directory')
    path=inside(root,raw/filename)
    if not path.is_file() or path.suffix.lower() not in MEDIA or not path.stat().st_size:
        raise ValueError('Input must be a nonempty local video in the raw directory')
    return path


def authorize(root,raw,filename):
    path=input_file(root,raw,filename)
    side=inside(root,path.with_name(path.name+'.clipforge-rights.json'))
    # Exclusive creation, no overwrite of old authorization for a changed file.
    data=receipt(path)
    with side.open('x',encoding='utf-8') as f:
        json.dump(data,f);f.flush();os.fsync(f.fileno())
    return data['sha256']


def verified(root,raw,side):
    side=inside(root,side)
    if side.stat().st_size>4096: raise ValueError('Invalid receipt size')
    record=json.loads(side.read_text(encoding='utf-8'))
    suffix='.clipforge-rights.json'
    if not side.name.endswith(suffix) or not valid(record): raise ValueError('Invalid source authorization')
    path=input_file(root,raw,side.name[:-len(suffix)])
    if digest(path)!=record['sha256']: raise ValueError('File changed after authorization')
    return path,record['sha256']


def claim(dbpath, sha):
    with closing(sqlite3.connect(dbpath,timeout=5)) as db:
        db.execute('CREATE TABLE IF NOT EXISTS inbox (sha256 TEXT PRIMARY KEY, state TEXT NOT NULL, job_id TEXT)')
        with db:
            return db.execute("INSERT OR IGNORE INTO inbox VALUES (?,'claimed',NULL)",(sha,)).rowcount==1


def finish(dbpath,sha,state,job=None):
    with closing(sqlite3.connect(dbpath,timeout=5)) as db,db:
        db.execute('UPDATE inbox SET state=?,job_id=? WHERE sha256=?',(state,job,sha))


def existing_job(jobs, sha):
    for p in jobs.base.glob('*/job.json'):
        p=inside(jobs.root,p)
        spec=json.loads(p.read_text(encoding='utf-8'))
        if (spec.get('local_source_receipt') or {}).get('sha256')==sha and not spec.get('parent'):
            return p.parent.name
    return None


def run_once(root,raw,dbpath,jobs):
    from pipeline.creator_jobs import read_json
    report={'submitted':0,'completed':0,'review_required':0,'skipped':0}
    for side in sorted(raw.glob('*.clipforge-rights.json')):
        try: path,sha=verified(root,raw,side)
        except (OSError,ValueError,TypeError):
            report['review_required']+=1;continue
        if not claim(dbpath,sha): report['skipped']+=1;continue
        jid=None
        try:
            prior=existing_job(jobs,sha)
            if prior:
                finish(dbpath,sha,'existing_job',prior);report['skipped']+=1;continue
            jid=jobs.submit({'source_type':'local','local':path.name,'authorized':'yes','local_origin':'yes',
                             'queue':'yes','expected_input_hash':sha})
            finish(dbpath,sha,'submitted',jid);report['submitted']+=1
            rc=jobs.processes[jid].wait()
            state=read_json(jobs.job(jid)/'state.json').get('status')
            # Any ambiguity remains claimed, never resubmitted automatically.
            done=(rc==0 and state=='completed')
            finish(dbpath,sha,'completed' if done else 'review_required',jid)
            report['completed' if done else 'review_required']+=1
        except Exception:
            finish(dbpath,sha,'review_required',jid);report['review_required']+=1
    return report


def recover_stale(dbpath,jobs):
    """Safely reconcile or release interrupted claimed/review_required inbox items.

    Completed jobs retain their completion mark cleanly; active pending/running jobs
    and active submissions are preserved untouched; failed, cancelled, or orphan
    claims with no running worker are released for explicit re-run.
    """
    from pipeline.creator_jobs import read_json
    report={'reclaimed':[],'marked_completed':[],'kept_active':[],'kept_review':[]}
    if not Path(dbpath).is_file():
        return report
    with closing(sqlite3.connect(dbpath,timeout=5)) as db:
        rows=db.execute("SELECT sha256,state,job_id FROM inbox WHERE state IN ('claimed','review_required')").fetchall()
        with db:
            for sha,state,jid in rows:
                resolved_jid=jid or existing_job(jobs,sha)
                if not resolved_jid:
                    if state=='claimed':
                        db.execute("DELETE FROM inbox WHERE sha256=?",(sha,))
                        report['reclaimed'].append({'sha256':sha,'reason':'no_job_created'})
                    else:
                        report['kept_review'].append({'sha256':sha,'reason':'missing_job'})
                    continue
                try:
                    jdir=jobs.job(resolved_jid)
                    st=read_json(jdir/'state.json')
                    jstatus=st.get('status')
                except (OSError,ValueError,KeyError):
                    jstatus=None
                    st={}
                if jstatus in ('pending','running'):
                    report['kept_active'].append({'sha256':sha,'job_id':resolved_jid,'status':jstatus})
                elif jstatus=='completed' and st.get('clips'):
                    db.execute("UPDATE inbox SET state='completed',job_id=? WHERE sha256=?",(resolved_jid,sha))
                    report['marked_completed'].append({'sha256':sha,'job_id':resolved_jid})
                elif jstatus in (None,'failed','cancelled','no_clips_generated'):
                    db.execute("DELETE FROM inbox WHERE sha256=?",(sha,))
                    report['reclaimed'].append({'sha256':sha,'job_id':resolved_jid,'status':jstatus or 'missing_state'})
                else:
                    report['kept_review'].append({'sha256':sha,'job_id':resolved_jid,'status':jstatus})
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('authorize','run','recover'));p.add_argument('--project',type=Path,default=ROOT)
    p.add_argument('--profile',required=True);p.add_argument('--file');p.add_argument('--confirm-rights',action='store_true')
    a=p.parse_args();root=no_links(a.project.absolute());os.chdir(root)
    # Always import engine code from this exact installation, not another workspace.
    if root!=ROOT: p.error('Run the copy of tools/local_inbox.py installed in the intended workspace')
    with ApplicationLock(inside(root,'data/master.lock')):
        cfgs=cl.configurations(root);path=cfgs.get(a.profile)
        if path is None or path.name!='config.yaml':raise ValueError('Select an active profile')
        cfg=cl.read_config(path)
        if cfg.get('source_acquisition') not in ('local_only','legacy_development') or cfg.get('privacy_consent_required') is not True:raise ValueError('Inbox requires an enrolled profile and per-file authorization')
        require(cfg)
        from pipeline.workspace_auth import validate_config_paths
        validate_config_paths(root,cfg)
        raw=inside(root,cfg.get('paths',{}).get('raw','data/raw'));raw.mkdir(parents=True,exist_ok=True)
        if a.action=='authorize':
            if not a.confirm_rights or not a.file:p.error('Specify --file and --confirm-rights for a lawfully supplied original video')
            authorize(root,raw,a.file);print('Local file authorization recorded. No video published.');return 0
        from pipeline.creator_jobs import CreatorJobs
        jobs=CreatorJobs(root,path)
        db=inside(root,jobs.base/'inbox.sqlite3')
        with ApplicationLock(inside(root,jobs.base/'inbox.lock')):
            if a.action=='recover':
                result=recover_stale(db,jobs)
                print(json.dumps(result,indent=2));return 0
            result=run_once(root,raw,db,jobs)
        print(json.dumps(result,indent=2));return int(bool(result['review_required']))

if __name__=='__main__':
    try:raise SystemExit(main())
    except (OSError,ValueError,RuntimeError,sqlite3.Error) as exc:
        print('Inbox stopped:',str(exc),file=sys.stderr);raise SystemExit(1)
