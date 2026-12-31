"""Optional YuNet single-subject crop: face localization, not face recognition."""
import math
from pathlib import Path
from pipeline.smart_reframe import ReframePlan

def yunet_plan(video_path,start,duration,target_width,target_height,model=None):
    import cv2
    import numpy as np
    create=getattr(getattr(cv2,'FaceDetectorYN',None),'create',None) or getattr(cv2,'FaceDetectorYN_create',None)
    if create is None: return None
    if model:
        model=Path(model)
        if not model.is_file(): return None
    else:
        choices=sorted(Path('models').rglob('*yunet*.onnx')) if Path('models').is_dir() else []
        if not choices: return None
        model=choices[-1]
    if duration<=0: return None
    detector=create(str(model),'',(320,320),.75,.3,5000)
    cap=cv2.VideoCapture(str(video_path)); points=[]; readable=0; ambiguous=0
    try:
        for t in np.linspace(0,max(.001,duration-.15),min(24,max(5,math.ceil(duration/1.5)))):
            cap.set(cv2.CAP_PROP_POS_MSEC,(start+float(t))*1000)
            ok,frame=cap.read()
            if not ok: continue
            readable+=1; h,w=frame.shape[:2]
            if w/h<=target_width/target_height*1.1: return None
            scale=min(1.,640/w); small=cv2.resize(frame,(max(1,round(w*scale)),max(1,round(h*scale))))
            sh,sw=small.shape[:2]; detector.setInputSize((sw,sh)); _,faces=detector.detect(small)
            if faces is None or len(faces)==0: continue
            faces=sorted(faces,key=lambda b:float(b[2]*b[3]),reverse=True)
            x,y,fw,fh=map(float,faces[0][:4]); cx=(x+fw/2)/sw; cy=(y+fh/2)/sh
            if not 0<=cx<=1 or not 0<=cy<=1: continue
            crop_fraction=(target_width/target_height)/(w/h)
            if fw/sw>crop_fraction*.85 or any(b[2]*b[3]>=fw*fh*.4 and abs((b[0]+b[2]/2)/sw-cx)>crop_fraction*.35 for b in faces[1:]):
                ambiguous+=1; continue
            points.append((float(t),cx,cy))
    finally: cap.release()
    if readable<4 or len(points)<max(4,math.ceil(readable*.65)) or ambiguous: return None
    if any(abs(a[1]-b[1])>.28 for a,b in zip(points,points[1:])): return None
    smoothed=[(t,float(np.median([p[1] for p in points[max(0,i-1):i+2]]))) for i,(t,_,__) in enumerate(points)]
    if smoothed[0][0]>0: smoothed.insert(0,(0.,smoothed[0][1]))
    if smoothed[-1][0]<duration: smoothed.append((float(duration),smoothed[-1][1]))
    return ReframePlan(tuple(smoothed),.20 if np.median([p[2] for p in points])>.60 else .80)


def corner_facecam(video_path,start,duration,model=None):
    """Estimate a stable corner face region, not the exact webcam border.

    Reject ambiguous frames and moving faces; callers retain a manual rectangle.
    """
    import cv2
    import numpy as np
    create=getattr(getattr(cv2,'FaceDetectorYN',None),'create',None) or getattr(cv2,'FaceDetectorYN_create',None)
    if not create or duration<=0: return None
    choices=sorted(Path('models').rglob('*yunet*.onnx')) if Path('models').is_dir() else []
    model=Path(model) if model else (choices[-1] if choices else None)
    if model is None or not model.is_file(): return None
    detector=create(str(model),'',(320,320),.80,.3,5000)
    cap=cv2.VideoCapture(str(video_path)); points=[]; readable=0
    try:
        for t in np.linspace(0,max(0,duration-.2),8):
            cap.set(cv2.CAP_PROP_POS_MSEC,(start+float(t))*1000)
            ok,frame=cap.read()
            if not ok: continue
            readable+=1; h,w=frame.shape[:2]; scale=min(1,640/w)
            small=cv2.resize(frame,(max(1,round(w*scale)),max(1,round(h*scale))))
            sh,sw=small.shape[:2]; detector.setInputSize((sw,sh)); _,faces=detector.detect(small)
            if faces is None: continue
            eligible=[]
            for x,y,fw,fh,*_ in faces:
                cx=(x+fw/2)/sw; cy=(y+fh/2)/sh
                if (cx<.35 or cx>.65) and (cy<.35 or cy>.65) and .025<fw/sw<.22 and .04<fh/sh<.35:
                    eligible.append((cx,cy,fw/sw,fh/sh))
            if len(eligible)>1: return None
            if eligible: points.append(eligible[0])
    finally: cap.release()
    if readable<5 or len(points)<max(5,math.ceil(.75*readable)): return None
    values=np.asarray(points); cx,cy,fw,fh=np.median(values,axis=0)
    if np.max(np.abs(values[:,:2]-[cx,cy]))>.06: return None
    rw=min(.45,max(.12,float(fw)*2.5)); rh=min(.55,max(.15,float(fh)*2.5))
    return (float(np.clip(cx-rw/2,0,1-rw)),float(np.clip(cy-rh/2,0,1-rh)),rw,rh)


def track_faces_hud(video_path, start, duration, model=None, samples=6):
    """Return bounded face HUD boxes mapped to normalized 0..1 coordinates for editorial overlays."""
    try:
        import cv2
        import numpy as np
        create = getattr(getattr(cv2, 'FaceDetectorYN', None), 'create', None) or getattr(cv2, 'FaceDetectorYN_create', None)
        if not create or duration <= 0:
            return []
        choices = sorted(Path('models').rglob('*yunet*.onnx')) if Path('models').is_dir() else []
        model_path = Path(model) if model else (choices[-1] if choices else None)
        if model_path is None or not model_path.is_file():
            return []
        detector = create(str(model_path), '', (320, 320), .75, .3, 5000)
        cap = cv2.VideoCapture(str(video_path))
        results = []
        try:
            for t in np.linspace(0.5, max(0.6, duration - 0.5), max(2, min(8, int(samples)))):
                cap.set(cv2.CAP_PROP_POS_MSEC, (start + float(t)) * 1000)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                h, w = frame.shape[:2]
                scale = min(1.0, 480.0 / w)
                small = cv2.resize(frame, (max(1, round(w * scale)), max(1, round(h * scale))))
                sh, sw = small.shape[:2]
                detector.setInputSize((sw, sh))
                _, faces = detector.detect(small)
                if faces is None or len(faces) == 0:
                    continue
                best = max(faces, key=lambda b: float(b[2] * b[3]))
                fx, fy, fw, fh = map(float, best[:4])
                results.append({
                    't': round(float(t), 2),
                    'cx': round((fx + fw / 2) / sw, 4),
                    'cy': round((fy + fh / 2) / sh, 4),
                    'w': round(min(0.45, max(0.14, (fw / sw) * 1.45)), 4),
                    'h': round(min(0.65, max(0.20, (fh / sh) * 1.55)), 4),
                })
        finally:
            cap.release()
        return results
    except Exception:
        return []
