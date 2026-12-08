"""Regenerate ClipForge's original instrumental beds. No external samples."""
import hashlib
import json
import subprocess
import tempfile
import wave
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TRACKS = [
 ('quiet_orbit','Quiet Orbit','calm',76,[(60,64,67,71),(57,60,64,67),(53,57,60,64),(55,59,62,65)]),
 ('soft_focus','Soft Focus','calm',84,[(62,65,69,72),(58,62,65,69),(65,69,72,76),(60,64,67,70)]),
 ('neon_stride','Neon Stride','energy',116,[(57,60,64,67),(53,57,60,64),(60,64,67,71),(55,59,62,65)]),
 ('pixel_pulse','Pixel Pulse','energy',124,[(52,55,59,62),(48,52,55,59),(55,59,62,66),(50,54,57,60)]),
 ('open_horizon','Open Horizon','uplift',96,[(60,64,67,74),(55,59,62,69),(57,60,64,71),(53,57,60,67)]),
 ('daybreak','Daybreak','uplift',100,[(62,66,69,76),(59,62,66,73),(55,59,62,69),(57,61,64,71)]),
]


def build(name,mood,bpm,chords,path):
    sr=32000; beat=60/bpm; bars=16; n=round(sr*beat*4*bars)
    rng=np.random.default_rng(int(hashlib.sha256(name.encode()).hexdigest()[:8],16)); audio=np.zeros((n,2),dtype=np.float64)
    def add(x,at,pan=0):
        i=round(at*sr); length=min(len(x),n-i)
        if length>0:
            audio[i:i+length,0]+=x[:length]*np.sqrt((1-pan)/2)
            audio[i:i+length,1]+=x[:length]*np.sqrt((1+pan)/2)
    def tone(midi,at,length,amp,pan=0,pad=False):
        t=np.arange(round(length*sr))/sr; f=440*2**((midi-69)/12)
        envelope=np.minimum(t/(.22 if pad else .018),1)*np.minimum((length-t)/(.35 if pad else .08),1).clip(0,1)
        if not pad: envelope*=np.exp(-t/max(.08,length*.55))
        sig=np.sin(2*np.pi*f*t)+(.10 if pad else .23)*np.sin(4*np.pi*f*t)+.05*np.sin(6*np.pi*f*t)
        add(sig*envelope*amp,at,pan)
    for b in range(bars):
        chord=chords[b%4]; at=b*4*beat
        for j,note in enumerate(chord): tone(note,at,beat*3.95,.035,-.55+j*.36,True)
        for j in range(8):
            if mood=='calm' and j%2==1: continue
            note=chord[(j+(b//4))%4]+(12 if j in (4,7) else 0)
            tone(note,at+j*.5*beat,beat*(.85 if mood=='energy' else 1.55),.085 if mood=='energy' else .045,(-1)**j*.32)
        for j in ([0,1.5,2,3.5] if mood=='energy' else [0,2]):
            tone(chord[0]-12,at+j*beat,beat*.92,.11 if mood=='energy' else .065)
        if mood!='calm':
            for j in range(4):
                t=np.arange(round(.18*sr))/sr
                kick=np.sin(2*np.pi*(48*t+40*(1-np.exp(-t*38))/38))*np.exp(-t*25)*.14
                add(kick,at+j*beat)
                t=np.arange(round(.055*sr))/sr; noise=rng.normal(0,1,len(t)); noise=np.diff(noise,prepend=0)*np.exp(-t*80)*.012
                add(noise,at+(j+.5)*beat,(-1)**j*.45)
    fade=min(sr//2,n//4);audio[:fade]*=np.linspace(0,1,fade)[:,None];audio[-fade:]*=np.linspace(1,0,fade)[:,None]
    audio*=.72/max(.001,float(np.max(np.abs(audio))))
    with tempfile.TemporaryDirectory() as d:
        wav=Path(d)/'bed.wav'
        with wave.open(str(wav),'wb') as f:
            f.setnchannels(2);f.setsampwidth(2);f.setframerate(sr);f.writeframes((audio*32767).astype('<i2').tobytes())
        subprocess.run(['ffmpeg','-v','error','-y','-i',str(wav),'-map_metadata','-1','-c:a','libmp3lame','-b:a','128k',str(path)],check=True,timeout=60)


def main():
    folder=ROOT/'assets'/'music_builtin';folder.mkdir(parents=True,exist_ok=True);rows=[]
    for name,title,mood,bpm,chords in TRACKS:
        path=folder/('cf_original_'+name+'.mp3');build(name,mood,bpm,chords,path)
        rows.append(dict(file=path.name,title=title,mood=mood,bpm=bpm,origin='Original procedural synthesis; no external recordings or samples',permission='May use, edit and publish in your videos, including monetized videos; no attribution required for this bundled audio',sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    (folder/'catalog.json').write_text(json.dumps(rows,indent=2)+'\n',encoding='utf-8')

if __name__=='__main__': main()
