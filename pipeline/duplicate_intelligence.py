"""Conservative, local duplicate review. No automatic deletion or approval."""
import json
import math
import re
import subprocess
from pathlib import Path

from pipeline.application_lock import ApplicationLock
from pipeline.publishing_queue import PublishingQueue


def fingerprint(clip, samples=12):
    import cv2
    import numpy as np
    path = Path(clip['video_path'])
    digest = PublishingQueue.calculate_hash(path)
    frames = []
    decoded = 0
    cap = cv2.VideoCapture(str(path))
    try:
        frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        count = int(frame_count) if math.isfinite(frame_count) else 0
        if count > 0:
            for i in np.linspace(0, count-1, samples):
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
                ok, frame = cap.read()
                if not ok: continue
                decoded += 1
                gray = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (32,32)).astype('float32')
                if gray.std() < 3: continue
                coeff = cv2.dct(gray)[:8,:8].flatten()[1:]
                frames.append(''.join('1' if v > np.median(coeff) else '0' for v in coeff))
    finally:
        cap.release()
    if decoded<max(1,samples//2):
        from pipeline.preview_media import probe
        try: duration=float(probe(path)['format']['duration'])
        except (ValueError,KeyError,TypeError): duration=0
        if duration>0:
            frames=[]; decoded=0
            for t in np.linspace(.05*duration,.95*duration,samples):
                try:
                    raw=subprocess.run(['ffmpeg','-nostdin','-v','error','-ss',str(float(t)),'-threads','2','-i',str(path),'-frames:v','1','-vf','scale=32:32,format=gray','-threads','1','-f','rawvideo','-'],capture_output=True,check=True,timeout=20).stdout
                    if len(raw)!=1024: continue
                    decoded+=1; gray=np.frombuffer(raw,dtype=np.uint8).reshape(32,32).astype('float32')
                    if gray.std()<3: continue
                    coeff=cv2.dct(gray)[:8,:8].flatten()[1:]
                    frames.append(''.join('1' if v>np.median(coeff) else '0' for v in coeff))
                except (OSError,subprocess.SubprocessError): continue
    if decoded<max(1,samples//2): raise ValueError('Unable to decode enough frames for duplicate assessment')
    audio = []
    try:
        proc = subprocess.run(['ffmpeg','-nostdin','-v','error','-i',str(path),'-t','120','-vn','-ac','1','-ar','8000','-f','s16le','-'],capture_output=True,timeout=45,check=True)
        wave = np.frombuffer(proc.stdout,dtype='<i2').astype(float)
        for i in range(0,len(wave)-8000+1,8000):
            w = wave[i:i+8000]
            if np.std(w)<30: continue
            spectrum = np.abs(np.fft.rfft(w*np.hanning(len(w))))**2
            bands = np.array([spectrum[a:b].sum() for a,b in zip(range(20,2020,100),range(120,2120,100))])
            audio.append(np.log1p(bands).tolist())
    except (OSError, subprocess.SubprocessError):
        pass
    text = re.findall(r'\w+', str(clip.get('transcript') or '').lower())
    shingles = sorted({' '.join(text[i:i+3]) for i in range(len(text)-2)}) if len(text)>=12 else []
    start,end = clip.get('start'),clip.get('end')
    if not all(isinstance(x,(int,float)) and math.isfinite(x) for x in (start,end)) or start<0 or end<=start:
        start=end=None
    if PublishingQueue.calculate_hash(path) != digest:
        raise ValueError("Video changed during fingerprinting")
    return dict(hash=digest, frames=frames, audio=audio, shingles=shingles, source=clip.get('source_url'), start=start,end=end)


def compare(a,b,a_shingles=None):
    import numpy as np
    scores={}
    if a['hash']==b['hash']: scores['exact']=1.0
    if a['source'] and a['source']==b['source'] and None not in (a['start'],a['end'],b['start'],b['end']):
        scores['overlap']=max(0,min(a['end'],b['end'])-max(a['start'],b['start']))/min(a['end']-a['start'],b['end']-b['start'])
    if min(len(a['frames']),len(b['frames']))>=6:
        # Ordered normalized-time comparison, not arbitrary frame matches.
        n=min(len(a['frames']),len(b['frames']))
        aa=[a['frames'][round(i*(len(a['frames'])-1)/(n-1))] for i in range(n)]
        bb=[b['frames'][round(i*(len(b['frames'])-1)/(n-1))] for i in range(n)]
        scores['visual']=sum(1-sum(x!=y for x,y in zip(p,q))/len(p) for p,q in zip(aa,bb))/n
    if min(len(a['audio']),len(b['audio']))>=5:
        n=min(len(a['audio']),len(b['audio']))
        aa=np.array(a['audio'])[np.linspace(0,len(a['audio'])-1,n).round().astype(int)]
        bb=np.array(b['audio'])[np.linspace(0,len(b['audio'])-1,n).round().astype(int)]
        aa-=aa.mean(axis=1,keepdims=True); bb-=bb.mean(axis=1,keepdims=True)
        norms=np.linalg.norm(aa,axis=1)*np.linalg.norm(bb,axis=1)
        scores['audio']=float(np.mean(np.divide((aa*bb).sum(axis=1),norms,out=np.zeros(n),where=norms>0)))
    if a['shingles'] and b['shingles']:
        x=a_shingles if a_shingles is not None else set(a['shingles'])
        y=set(b['shingles'])
        scores['text']=len(x&y)/len(x|y)
    return scores


def suspected(s):
    return s.get('exact',0)==1 or s.get('overlap',0)>=.8 or s.get('visual',0)>=.94 or s.get('text',0)>=.8 or (s.get('visual',0)>=.85 and s.get('audio',0)>=.90)


class DuplicateIndex:
    def __init__(self, database):
        self.queue=PublishingQueue(database)
        self.lock=ApplicationLock(str(Path(database).resolve())+'.fingerprints.lock')
        with self.queue.connect() as c:
            c.execute('CREATE TABLE IF NOT EXISTS clip_fingerprints (queue_id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, matches TEXT NOT NULL, reviewed INTEGER NOT NULL DEFAULT 0)')

    def has_fingerprint(self, clip):
        with self.queue.connect() as c:
            row=c.execute("SELECT fingerprint FROM clip_fingerprints WHERE queue_id=?",(clip["id"],)).fetchone()
        return bool(row and json.loads(row["fingerprint"]).get("hash")==clip["video_hash"])

    def fingerprinted_hashes(self, channel_id=None):
        """Return {queue_id: video_hash} for stored fingerprints without re-decoding."""
        with self.queue.connect() as c:
            if channel_id is None:
                rows=c.execute("SELECT queue_id, fingerprint FROM clip_fingerprints").fetchall()
            else:
                rows=c.execute(
                    "SELECT f.queue_id, f.fingerprint FROM clip_fingerprints f "
                    "JOIN publishing_queue q ON q.id=f.queue_id WHERE q.channel_id=?",
                    (channel_id,)
                ).fetchall()
        out={}
        for row in rows:
            try:
                out[row["queue_id"]]=json.loads(row["fingerprint"]).get("hash")
            except (TypeError, ValueError):
                continue
        return out

    def inspect(self, clip, metadata=None, historical=False):
        """Persist assessment; existing review is preserved only for unchanged content."""
        with self.lock:
            with self.queue.connect() as c:
                row=c.execute('SELECT * FROM clip_fingerprints WHERE queue_id=?',(clip['id'],)).fetchone()
                if row and metadata is None:
                    fp=json.loads(row['fingerprint'])
                    # The local expiry receipt preserves duplicate protection after
                    # a settled remote identifier is deleted. Never bypass the hash
                    # check for a current upload or an unverified historical row.
                    expired = (historical and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='api_metadata_expirations'").fetchone()
                               and c.execute("SELECT 1 FROM api_metadata_expirations WHERE queue_id=?",(clip['id'],)).fetchone())
                    if historical and clip.get('status') in {'uploaded','published'} and (clip.get('youtube_video_id') or expired) and not Path(clip['video_path']).exists():
                        pass  # durable historical evidence; current upload must still have media
                    elif PublishingQueue.calculate_hash(clip['video_path'])!=fp['hash']:
                        raise ValueError('Clip changed since fingerprinting')
                else:
                    fp=fingerprint(dict(clip, **{k:v for k,v in (metadata or {}).items() if k in ('start','end','transcript')}))
            if fp['hash']!=clip['video_hash']: raise ValueError('Queue hash mismatch')
            matches=[]
            fp_shingles=set(fp['shingles']) if fp.get('shingles') else None
            with self.queue.connect() as c:
                for prior in c.execute('SELECT f.queue_id,f.fingerprint FROM clip_fingerprints f JOIN publishing_queue q ON q.id=f.queue_id WHERE q.channel_id=? AND q.status!=\'rejected\' AND f.queue_id<? ORDER BY f.queue_id',(clip['channel_id'],clip['id'])):
                    s=compare(fp,json.loads(prior['fingerprint']),a_shingles=fp_shingles)
                    if suspected(s): matches.append(dict(queue_id=prior['queue_id'],scores=s))
                matched_ids={m['queue_id'] for m in matches}
                unfingerprinted_prior_ids=[]
                unfingerprinted_uploaded_ids=[]
                # Fallback exact-hash duplicate protection against historical records whose
                # source media is missing and no full perceptual fingerprint was saved.
                for prior_row in c.execute(
                    "SELECT q.id, q.video_hash, q.status FROM publishing_queue q "
                    "LEFT JOIN clip_fingerprints f ON f.queue_id=q.id "
                    "WHERE q.channel_id=? AND q.status!='rejected' AND q.id<? AND f.queue_id IS NULL ORDER BY q.id",
                    (clip['channel_id'],clip['id'])
                ):
                    unfingerprinted_prior_ids.append(prior_row['id'])
                    if prior_row['status'] in ('uploaded','published','uploading'):
                        unfingerprinted_uploaded_ids.append(prior_row['id'])
                    if prior_row['id'] not in matched_ids and prior_row['video_hash']==fp['hash']:
                        matches.append(dict(queue_id=prior_row['id'],scores={'exact':1.0}))
                        matched_ids.add(prior_row['id'])
                matches.sort(key=lambda m:m['queue_id'])
                reviewed=bool(row and row['reviewed'] and json.loads(row['matches'])==matches and json.loads(row['fingerprint'])==fp)
                c.execute('INSERT INTO clip_fingerprints VALUES (?,?,?,?) ON CONFLICT(queue_id) DO UPDATE SET fingerprint=excluded.fingerprint,matches=excluded.matches,reviewed=excluded.reviewed',(clip['id'],json.dumps(fp),json.dumps(matches),int(reviewed)))
            self.last_assessment=dict(
                incomplete_verification=bool(unfingerprinted_prior_ids),
                unfingerprinted_prior_ids=unfingerprinted_prior_ids,
                unfingerprinted_uploaded_ids=unfingerprinted_uploaded_ids,
                coverage_status=('incomplete' if unfingerprinted_prior_ids else 'complete'),
            )
            return dict(matches=matches,reviewed=reviewed)

    def assess(self, clip, metadata=None, historical=False):
        res = self.inspect(clip, metadata=metadata, historical=historical)
        cov = getattr(self, 'last_assessment', {})
        return dict(
            res,
            incomplete_verification=bool(cov.get('incomplete_verification', False)),
            unfingerprinted_prior_ids=list(cov.get('unfingerprinted_prior_ids', [])),
            unfingerprinted_uploaded_ids=list(cov.get('unfingerprinted_uploaded_ids', [])),
            coverage_status=cov.get('coverage_status', 'complete'),
        )

    def review(self, queue_id):
        with self.lock, self.queue.connect() as c:
            row=c.execute("SELECT matches FROM clip_fingerprints WHERE queue_id=?",(queue_id,)).fetchone()
            if not row or not json.loads(row["matches"]): return False
            return c.execute("UPDATE clip_fingerprints SET reviewed=1 WHERE queue_id=?",(queue_id,)).rowcount==1

    def list(self):
        with self.queue.connect() as c:
            return [dict(queue_id=r['queue_id'],matches=json.loads(r['matches']),reviewed=bool(r['reviewed'])) for r in c.execute('SELECT queue_id,matches,reviewed FROM clip_fingerprints ORDER BY queue_id')]


def index_registered_metadata(queue, metadata, channel):
    """Associate source transcript/timestamps only with the exact registered file path."""
    index=DuplicateIndex(queue.database_path)
    rows={(c['video_hash'],c['channel_id']):c for c in queue.get_clips()}
    assessed=0
    for item in metadata:
        digest=queue.calculate_hash(item['video_path'])
        clip=rows.get((digest,channel))
        if clip and Path(clip['video_path']).resolve()==Path(item['video_path']).resolve():
            index.inspect(clip,item); assessed+=1
    return assessed
