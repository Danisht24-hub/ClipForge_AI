"""Optional face-guided reframing with conservative blurred-background fallback.
No face recognition or identification is performed.
"""
import math
from dataclasses import dataclass


@dataclass(frozen=True)
class ReframePlan:
    centers: tuple
    caption_fraction: float


def estimate_reframe(video_path, start, duration, target_width=1080, target_height=1920):
    import cv2
    import numpy as np
    if duration<=0 or target_width<=0 or target_height<=0:
        return None
    # Graceful fallback for OpenCV builds without Haar cascade support.
    if not hasattr(cv2, "CascadeClassifier"):
        return None

    cascade_directory = getattr(
        getattr(cv2, "data", None),
        "haarcascades",
        None
    )

    if not cascade_directory:
        return None

    from pathlib import Path

    cascade_path = Path(cascade_directory) / "haarcascade_frontalface_default.xml"

    if not cascade_path.is_file():
        return None

    detector = cv2.CascadeClassifier(str(cascade_path))

    if detector.empty():
        return None
    cap=cv2.VideoCapture(str(video_path)); points=[]; ambiguous=0; readable=0
    try:
        for t in np.linspace(0,max(0,duration-.2),min(15,max(5,math.ceil(duration/2)))):
            cap.set(cv2.CAP_PROP_POS_MSEC,float(start+t)*1000)
            ok,frame=cap.read()
            if not ok: continue
            readable+=1
            h,w=frame.shape[:2]
            # Keep portrait/narrow footage in the normal layout.
            if w/h<=target_width/target_height*1.1: return None
            scale=min(1,640/w); small=cv2.resize(frame,(max(1,round(w*scale)),max(1,round(h*scale))))
            sh,sw=small.shape[:2]
            gray=cv2.cvtColor(small,cv2.COLOR_BGR2GRAY)
            faces=detector.detectMultiScale(gray,scaleFactor=1.1,minNeighbors=5,minSize=(24,24))
            if len(faces)==0: continue
            faces=sorted(faces,key=lambda f:int(f[2])*int(f[3]),reverse=True)
            x,y,fw,fh=map(float,faces[0]); cx=(x+fw/2)/sw; cy=(y+fh/2)/sh
            crop_fraction=(target_width/target_height)/(w/h)
            if fw/sw>crop_fraction*.85: ambiguous+=1; continue
            if any((b[2]*b[3]>=fw*fh*.4 and abs((b[0]+b[2]/2)/sw-cx)>crop_fraction*.35) for b in faces[1:]):
                ambiguous+=1; continue
            points.append((float(t),cx,cy))
    finally: cap.release()
    if readable<4 or len(points)<max(4,math.ceil(readable*.65)) or ambiguous>0:
        return None
    # Large jumps probably indicate speaker switches or detector mistakes.
    if any(abs(a[1]-b[1])>.28 for a,b in zip(points,points[1:])): return None
    smoothed=[]
    for i,(t,cx,cy) in enumerate(points):
        neighborhood=points[max(0,i-1):min(len(points),i+2)]
        smoothed.append((t,float(np.median([p[1] for p in neighborhood]))))
    if smoothed[0][0]>0: smoothed.insert(0,(0.,smoothed[0][1]))
    if smoothed[-1][0]<duration: smoothed.append((float(duration),smoothed[-1][1]))
    # Position captions on the opposite vertical side of the median face.
    caption=.20 if float(np.median([p[2] for p in points]))>.60 else .80
    return ReframePlan(tuple(smoothed),caption)


def crop_filter(plan,width,height):
    if type(width) is not int or type(height) is not int or width<2 or height<2 or width%2 or height%2:
        raise ValueError('Even positive output dimensions are required')
    points=list(plan.centers)
    if not points or any(not math.isfinite(t) or t<0 or not math.isfinite(x) or not 0<=x<=1 for t,x in points):
        raise ValueError('Invalid reframe coordinates')
    if any(b[0]<=a[0] for a,b in zip(points,points[1:])): raise ValueError('Reframe timestamps must increase')
    expression=f'{points[-1][1]:.6f}'
    for (t0,x0),(t1,x1) in reversed(list(zip(points,points[1:]))):
        expression=(f'if(lt(t,{t1:.6f}),{x0:.6f}+({x1-x0:.6f})*max(0,t-{t0:.6f})/{t1-t0:.6f},{expression})')
    return (f"[0:v]setpts=PTS-STARTPTS,crop=w='trunc(min(iw,ih*{width}/{height})/2)*2':"
            f"h='trunc(min(ih,iw*{height}/{width})/2)*2':"
            f"x='max(0,min(iw-ow,({expression})*iw-ow/2))':y='(ih-oh)/2',"
            f'scale={width}:{height},setsar=1[vertical]')
