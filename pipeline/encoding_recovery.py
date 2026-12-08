"""One persistent retry for terminal failures fixed by the UTF-8 upgrade."""
from pipeline.source_config import SourceConfigManager


def retry_encoding_failures(config, queue):
    sources = {s.id for s in SourceConfigManager(config.get('source_monitor',{}).get('sources_file','sources.yaml')).load() if s.enabled and s.reuse_authorized}
    if not sources: return []
    retried=[]
    with queue._connect() as con:
        con.execute('BEGIN IMMEDIATE')
        con.execute('CREATE TABLE IF NOT EXISTS stability_retries (job_id INTEGER, reason TEXT, retried_at TEXT, PRIMARY KEY(job_id,reason))')
        rows=con.execute("SELECT id,source_id,error_message FROM processing_jobs WHERE status='failed' AND reuse_authorized=1 AND NOT EXISTS (SELECT 1 FROM stability_retries WHERE job_id=processing_jobs.id AND reason='utf8-v14')").fetchall()
        for row in rows:
            err=str(row['error_message'] or '').lower()
            if row['source_id'] not in sources or not ('unicodeencodeerror' in err or 'charmap' in err and 'encode' in err): continue
            now=queue._now()
            changed=con.execute("UPDATE processing_jobs SET status='pending', attempts=0,completed_at=NULL,next_attempt_at=NULL,started_at=NULL,worker_id=NULL,claim_token=NULL,heartbeat_at=NULL,metadata_verified=0,error_message=NULL,result_json=NULL,updated_at=? WHERE id=? AND status='failed' AND reuse_authorized=1",(now,row['id'])).rowcount
            if changed:
                con.execute("INSERT INTO stability_retries VALUES (?,'utf8-v14',?)",(row['id'],now));retried.append(row['id'])
    return retried


def retry_fixed_long_audio_failures(config, queue):
    """One extra eligible attempt for the exact known pre-chunking allocation error.

    Do not reset authentication errors, cancelled jobs, completed jobs or other
    memory failures. The storage gate and live source verification still apply.
    """
    import re
    sources={s.id for s in SourceConfigManager(config.get('source_monitor',{}).get('sources_file','sources.yaml')).load() if s.enabled and s.reuse_authorized}
    if not sources: return []
    retried=[]
    with queue._connect() as con:
        con.execute('BEGIN IMMEDIATE')
        con.execute('CREATE TABLE IF NOT EXISTS stability_retries (job_id INTEGER, reason TEXT, retried_at TEXT, PRIMARY KEY(job_id,reason))')
        rows=con.execute("SELECT id,source_id,error_message FROM processing_jobs WHERE status='failed' AND reuse_authorized=1 AND NOT EXISTS (SELECT 1 FROM stability_retries WHERE job_id=processing_jobs.id AND reason='chunked-audio-v141')").fetchall()
        for row in rows:
            err=str(row['error_message'] or '')
            if row['source_id'] not in sources or not re.search(r'Unable to allocate .* for an array with shape \(1,\s*\d+,\s*201\) and data type complex128',err,re.I): continue
            now=queue._now()
            changed=con.execute("UPDATE processing_jobs SET status='pending',attempts=MAX(0,max_attempts-1),completed_at=NULL,next_attempt_at=NULL,started_at=NULL,worker_id=NULL,claim_token=NULL,heartbeat_at=NULL,metadata_verified=0,error_message=NULL,result_json=NULL,updated_at=? WHERE id=? AND status='failed' AND reuse_authorized=1",(now,row['id'])).rowcount
            if changed:
                con.execute("INSERT INTO stability_retries VALUES (?,'chunked-audio-v141',?)",(row['id'],now));retried.append(row['id'])
    return retried
