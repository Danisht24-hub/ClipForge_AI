"""Generate a short branded outro from a profile image and text (Pillow + FFmpeg)."""
import json
from pathlib import Path
import subprocess

THEMES={"midnight":("#101827","#ffffff","#82d9cf","#293c59"),"plum":("#251432","#fff4fc","#e9a9ff","#5b3574"),"ocean":("#062a37","#e8ffff","#67e8f9","#155567"),"paper":("#f1eee6","#1b2636","#176b72","#c5d9db")}
ANIMATIONS=("fade","zoom","static")

def build_outro(brand,work,video):
    from PIL import Image,ImageDraw,ImageFont,ImageOps
    brand=Path(brand).resolve(); data=json.loads(brand.read_text(encoding='utf-8'))
    w,h,fps=(int(video[k]) for k in ('width','height','fps')); duration=float(data.get('duration',2.5))
    if not 1<=duration<=5: raise ValueError('Brand outro duration must be 1–5 seconds')
    name=str(data.get('name','')).strip()[:60]; cta=str(data.get('cta','Subscribe for more')).strip()[:80]
    if not name: raise ValueError('Brand name required')
    theme=data.get('theme','midnight'); animation=data.get('animation','fade')
    if theme not in THEMES or animation not in ANIMATIONS: raise ValueError('Invalid brand appearance')
    bg,fg,accent,avatar_color=THEMES[theme]
    image=Image.new('RGB',(w,h),bg); draw=ImageDraw.Draw(image)
    def font(size):
        for path in ('C:/Windows/Fonts/arialbd.ttf','/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf','DejaVuSans-Bold.ttf'):
            try: return ImageFont.truetype(path,size)
            except OSError: pass
        return ImageFont.load_default()
    avatar=int(w*.32); pos=((w-avatar)//2,int(h*.30)); photo=data.get('photo')
    if photo:
        p=(brand.parent/photo).resolve()
        if not p.is_relative_to(brand.parent) or p.suffix.lower() not in ('.png','.jpg','.jpeg'): raise ValueError('Invalid profile image')
        with Image.open(p) as raw: fitted=ImageOps.fit(raw.convert('RGB'),(avatar,avatar))
        mask=Image.new('L',(avatar,avatar)); ImageDraw.Draw(mask).ellipse((0,0,avatar-1,avatar-1),fill=255); image.paste(fitted,pos,mask)
    else: draw.ellipse((pos[0],pos[1],pos[0]+avatar,pos[1]+avatar),fill=avatar_color); draw.text((w/2,pos[1]+avatar/2),name[:1].upper(),font=font(int(avatar*.55)),anchor='mm',fill=fg)
    def line(text,y,size,color):
        f=font(size)
        while draw.textlength(text,font=f)>w*.88 and size>12:
            size-=2; f=font(size)
        draw.text((w/2,y),text,font=f,anchor='mm',fill=color)
    line(name,int(h*.57),int(w*.075),fg); line(cta,int(h*.65),int(w*.045),accent)
    frame=work/'brand_card.png'; image.save(frame); out=work/'brand_outro.mp4'
    fade=f'fade=t=in:st=0:d=0.35,fade=t=out:st={max(0.4,duration-0.3)}:d=0.3'
    vf={'fade':fade,'static':'null','zoom':f"zoompan=z='min(1.07,1+on*0.002)':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={w}x{h}:fps={fps},"+fade}[animation]
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-y','-loop','1','-i',str(frame),'-f','lavfi','-i','anullsrc=r=48000:cl=stereo','-t',str(duration),'-r',str(fps),'-vf',vf,'-c:v','libx264','-preset','fast','-pix_fmt','yuv420p','-c:a','aac','-movflags','+faststart',str(out)],check=True,timeout=120)
    return out
