"""Offline regression for conservative review recovery and bounded fair batches."""
import json
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from pipeline.backlog_quality import review_transcript, promote_pending, _attempted
from pipeline.intelligent_editing import source_classification, classify, evidence_path
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager

class FinalWindows(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.work=self.root/'job_1'/'attempt_a'
        self.work.mkdir(parents=True);(self.work/'clips').mkdir();(self.work/'transcripts').mkdir()
        self.cfg={'processing':{'workspace_directory':str(self.root)},'editing_v12':{'niche':'gaming'}}
        self.url='https://www.youtube.com/watch?v=abcdefghijk';self.video=self.work/'clips'/'clip.mp4'
        self.rendered=dict(video=str(self.video),start=10,end=30)
        self.clip=dict(source_url=self.url)
        self.report=dict(source_url=self.url, publishing_metadata_path=str(self.work/'publish.json'))
        self.job=dict(status='completed',metadata_verified=True,video_id='abcdefghijk',result=dict(workspace=str(self.work),source_metadata=dict(video_id='abcdefghijk',channel_id='fixture',video_url=self.url,duration_seconds=60)))
    def text(self):return review_transcript(self.cfg,self.clip,self.job,self.report,self.rendered)
    def write(self,p,obj):p.write_text(json.dumps(obj),encoding='utf-8')
    def test_exact_metadata_only(self):
        item=dict(video_path=str(self.video),start=10,end=30,source_url=self.url,transcript='walking tour')
        p=Path(self.report['publishing_metadata_path']);self.write(p,[item]);self.assertEqual(self.text(),'walking tour')
        self.write(p,[dict(item,end=40)]);self.assertEqual(self.text(),'')
        self.write(p,[dict(item,source_url='other')]);self.assertEqual(self.text(),'')
        self.write(p,[item,item]);self.assertEqual(self.text(),'')
        outside=self.root/'outside.json';self.write(outside,[item]);self.report['publishing_metadata_path']=str(outside);self.assertEqual(self.text(),'')
    def checkpoint(self):
        t=self.work/'transcripts'/'original.json'
        source=dict(version=1,video_id='abcdefghijk',channel_id='fixture',duration=60,relative='raw/source.mp4',sha256='a'*64)
        self.write(self.work/'source_checkpoint.json',source)
        self.write(t,dict(duration=60,segments=[dict(words=[dict(start=1,end=2,word='outside'),dict(start=11,end=12,word='walking'),dict(start=12,end=13,word='tour'),dict(start=29,end=31,word='crosses')]),dict(start=22,end=25,text='street interview')]))
        self.write(self.work/'transcript_checkpoint.json',dict(version=1,source_hash=source['sha256'],relative='transcripts/original.json',sha256=hashlib.sha256(t.read_bytes()).hexdigest()))
        return t
    def test_verified_checkpoint_slice_and_tamper(self):
        t=self.checkpoint();self.assertEqual(self.text(),'walking tour street interview')
        t.write_text('{}');self.assertEqual(self.text(),'')
    def test_checkpoint_wrong_job_and_nonfinite(self):
        self.checkpoint();self.job['metadata_verified']=False;self.assertEqual(self.text(),'');self.job['metadata_verified']=True
        self.job['video_id']='different';self.assertEqual(self.text(),'');self.job['video_id']='abcdefghijk'
        self.rendered['start']=float('nan');self.assertEqual(self.text(),'')
    def test_checkpoint_wrong_source_hash(self):
        self.checkpoint();p=self.work/'transcript_checkpoint.json';obj=json.loads(p.read_text());obj['source_hash']='b'*64;self.write(p,obj);self.assertEqual(self.text(),'')
    def test_context_cues_remain_conservative(self):
        self.assertEqual(classify('Cheese rolling race')['category'],'sports')
        self.assertEqual(source_classification(self.cfg,dict(title='Day out',category='gaming'),'street interview')['confidence'],'medium')
        self.assertEqual(source_classification(self.cfg,dict(title='Day in Korea',category='gaming'),'nice weather')['confidence'],'low')
        self.assertEqual(source_classification(self.cfg,dict(title='Random stream',category='gaming'),'football')['confidence'],'low')
        self.assertEqual(source_classification(self.cfg,dict(title='IRL gaming vlog',category='gaming'),'street interview')['confidence'],'low')
        self.assertEqual(source_classification(self.cfg,dict(title='Random stream',category='gaming'),'street interview and Minecraft gameplay')['confidence'],'low')
    def test_fair_probe_budget_and_protected_rows(self):
        q=PublishingQueue(self.root/'pub.db');rec=UploadRecoveryManager(q.database_path)
        cfg={'automation_policy':{'mode':'automatic_public'},'editing_v12':{'enabled':True},'publishing':{'channel_id':'default'},'duplicates':{'enabled':False}}
        for i in range(5):
            p=self.root/f'{i}.mp4';p.write_bytes(str(i).encode());q.add_clip(dict(clip_id=str(i),title='Fixture',video_path=str(p),duration=31))
            if i!=4:evidence_path(p).write_text('{}')
        _attempted.clear();self.addCleanup(_attempted.clear);calls=[]
        def held(cfg,c):calls.append(c['id']);raise ValueError('Content remains uncertain; preview required.')
        with patch('pipeline.backlog_quality.revalidate',side_effect=held),patch('pipeline.backlog_quality.time.monotonic',return_value=1000) as clock:
            outcomes={};self.assertEqual(promote_pending(cfg,q,rec,max_probes=2,outcomes=outcomes),0)
            self.assertEqual(outcomes,{1:'uncertain_content',2:'uncertain_content',3:'review_budget_deferred',4:'review_budget_deferred',5:'missing_editing_evidence'})
            # Long cycle gap: oldest probes are eligible again, but new clips come first.
            clock.return_value=2000;outcomes={};promote_pending(cfg,q,rec,max_probes=2,outcomes=outcomes)
            self.assertEqual(calls,[1,2,3,4]);self.assertEqual(len(outcomes),5)
        self.assertEqual(len(q.get_clips('pending_review')),5);self.assertEqual(rec.get_states(),[])

if __name__=='__main__':unittest.main(verbosity=2)
