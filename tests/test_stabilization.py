"""Offline regression checks; no network, credentials, media decoding or production DB."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from pipeline.processing_queue import ProcessingQueue
from pipeline.processing_scheduler import ProcessingScheduler
from pipeline.source_registry import SourceRegistry
from pipeline.publishing_handoff import PublishingHandoff
from pipeline.publishing_queue import PublishingQueue
from pipeline.upload_recovery import UploadRecoveryManager


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        registry = SourceRegistry(root/'source.db')
        queue = ProcessingQueue(root/'processing.db')
        registry.register_source('source', 'Source', channel_id='channel')
        url = 'https://www.youtube.com/watch?v=abcdefghijk'
        registry.register_video('source', 'abcdefghijk', url, status='processing')
        job_id = queue.add_job('source', 'abcdefghijk', url, reuse_authorized=True)
        job = queue.claim_next_job('worker', require_metadata_verified=False)
        assert queue.mark_completed(job_id, 'worker', job['claim_token'], {'metadata_verified': True})
        assert queue.get_job(job_id)['metadata_verified'] is True
        scheduler = ProcessingScheduler({}, registry=registry, queue=queue)
        assert scheduler.reconcile_discovered_jobs({}, limit=1) == 1
        assert registry.get_video('abcdefghijk')['status'] == 'processed'
        print('PASS: verified metadata and completed-job crash reconciliation')
        for i in range(3):
            registry.register_video('source', f'video{i}', f'https://example.com/{i}')
        first = registry.get_videos(status='discovered', limit=1)
        second = registry.get_videos(status='discovered', limit=1, before_id=first[0]['id'])
        assert first[0]['id'] > second[0]['id']
        print('PASS: keyset pagination')
        workspace = root/'workspace'; (workspace/'clips').mkdir(parents=True)
        clip = workspace/'clips'/'clip.mp4'; clip.write_bytes(b'fixture')
        metadata = workspace/'metadata.json'
        item = {'video_path': str(clip), 'source_url': url}
        metadata.write_text(json.dumps([item]))
        report = {'clips_generated': 1, 'metadata_generated': 1, 'clips': [{'video': str(clip)}], 'publishing_metadata_path': str(metadata)}
        job = {'result': {'workspace': str(workspace), 'report': report, 'source_metadata': {'video_url': url}}}
        handoff = PublishingHandoff.__new__(PublishingHandoff)
        assert handoff.load_metadata(job) == [item]
        outside = root/'outside.mp4'; outside.write_bytes(b'outside')
        metadata.write_text(json.dumps([dict(item, video_path=str(outside))]))
        try: handoff.load_metadata(job)
        except ValueError: pass
        else: raise AssertionError('Outside clip accepted')
        metadata.write_text(json.dumps([item, item]))
        try: handoff.load_metadata(job)
        except ValueError: pass
        else: raise AssertionError('Count mismatch accepted')
        print('PASS: handoff path and count validation')
        pq = PublishingQueue(root/'publishing.db'); recovery = UploadRecoveryManager(pq.database_path)
        pq.add_clip({'clip_id':'fixture','title':'fixture','video_path':str(clip)},auto_approve=True)
        row = pq.get_clips()[0]
        recovery.begin_attempt(row['id'], clip, row['video_hash'], clip.stat().st_size, 'channel')
        assert pq.get_clip(row['id'])['status'] == 'uploading'
        assert recovery.get_state(row['id'])['state'] == 'uploading'
        assert not recovery.get_orphaned_uploads()
        print('PASS: atomic upload reservation')
    print('ALL STABILIZATION CHECKS PASSED')

if __name__ == '__main__': main()
