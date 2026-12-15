"""Offline tests, no Google connection or model execution."""
from pathlib import Path
import tempfile
from pipeline.local_source_policy import local_only, require_remote, receipt, valid, verify_input
from pipeline.publishing_queue import PublishingQueue
from pipeline.publishing_authorization import PublishingAuthorization
from pipeline.channel_profiles import create_profile
from pipeline.privacy_consent import acknowledge
import yaml
from types import SimpleNamespace
from unittest.mock import patch
from pipeline.creator_jobs import CreatorJobs, read_json, write_json
import io

def refused(f):
    try: f()
    except ValueError: return
    raise AssertionError('Expected refusal')

def main():
    assert not local_only({})
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); path=create_profile(root,'fixture','UC'+'a'*22,{},require_consent=True)
        c=yaml.safe_load(path.read_text()); acknowledge(c)
        assert local_only(c); refused(lambda:require_remote(c)); require_remote({})
        source=root/'original.mp4'; source.write_bytes(b'original fixture')
        record=receipt(source); assert valid(record); verify_input(source,record)
        source.write_bytes(b'changed'); refused(lambda:verify_input(source,record))
        source.write_bytes(b'original fixture')
        q=PublishingQueue(c['publishing']['database_path']); auth=PublishingAuthorization(c)
        md={'clip_id':'local','video_path':str(source),'title':'fixture','_local_source_receipt':record}
        assert q.add_clip(md,'fixture',auto_approve=True)
        clip=q.get_clips()[0]; assert clip['status']=='pending_review'; assert auth.verify(clip)==(True,None)
        assert not auth.verify(dict(clip,channel_id='other'))[0]
        assert not auth.verify(dict(clip,video_hash='0'*64))[0]
        assert not auth.verify(dict(clip,source_url='https://www.youtube.com/watch?v=abcdefghijk'))[0]
        assert not q.add_clip(md,'fixture')
        other=root/'other.mp4'; other.write_bytes(b'no receipt')
        assert q.add_clip(dict(clip_id='other',video_path=str(other),title='fixture'),'fixture')
        assert not auth.verify(next(x for x in q.get_clips() if x['clip_id']=='other'))[0]
        refused(lambda:q.add_clip(dict(md,source_url='https://example.com'),'fixture'))
        with q.connect() as conn: conn.execute('DELETE FROM local_source_receipts')
        assert not auth.verify(clip)[0]
        # Use real isolated Creator Studio submission with a stubbed child process.
        c['lifecycle']['protect']=False
        path.write_text(yaml.safe_dump(c))
        jobs=CreatorJobs(root,path); jobs.raw.mkdir(parents=True,exist_ok=True)
        sample=jobs.raw/'input.mp4'; sample.write_bytes(b'local fixture')
        raw={'source_type':'local','local':sample.name,'authorized':'yes'}
        refused(lambda:jobs.submit(raw))
        refused(lambda:jobs.submit(dict(raw,source_type='youtube',url='https://www.youtube.com/watch?v=abcdefghijk')))
        refused(lambda:jobs.submit(dict(raw,local='../original.mp4',local_origin='yes')))
        with patch.object(jobs,'launch_worker',return_value=SimpleNamespace(poll=lambda:0)):
            jid=jobs.submit(dict(raw,local_origin='yes'))
            spec=read_json(jobs.job(jid)/'job.json'); verify_input(jobs.job(jid)/'input.mp4',spec['local_source_receipt'])
            assert sample.read_bytes()==b'local fixture'
            write_json(jobs.job(jid)/'state.json',{'status':'completed','clips':[]})
            revision=jobs.submit({'source_type':'regenerate','parent':jid,'authorized':'yes'})
            assert read_json(jobs.job(revision)/'job.json')['local_source_receipt']==spec['local_source_receipt']
            (jobs.job(jid)/'input.mp4').write_bytes(b'tampered')
            refused(lambda:jobs.submit({'source_type':'regenerate','parent':jid,'authorized':'yes'}))
            upload=SimpleNamespace(filename='browser.mp4',file=io.BytesIO(b'uploaded fixture'))
            uid=jobs.submit({'source_type':'upload','local_origin':'yes','authorized':'yes'},upload)
            verify_input(jobs.job(uid)/'input.mp4',read_json(jobs.job(uid)/'job.json')['local_source_receipt'])
    print('PASS: local and browser-upload submission, immutable parent receipt, path and remote refusal')
    print('PASS: local-only new profiles, legacy compatibility, source hash, atomic receipt, review default, destination/hash binding, missing receipt and remote-source refusal')
if __name__=='__main__': main()
