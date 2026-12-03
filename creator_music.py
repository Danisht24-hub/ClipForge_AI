"""Generate three original synthesized instrumental beds locally (no downloads)."""
import argparse
from pathlib import Path
import wave
import numpy as np
from pipeline.creator_jobs import CreatorJobs


def synthesize(path,tempo,progression,bright=False):
    rate=24000; beat=60/tempo; seconds=beat*32; audio=np.zeros(round(rate*seconds),dtype=np.float64)
    def note(midi,start,duration,volume):
        offset=round(start*rate); length=min(round(duration*rate),len(audio)-offset)
        if length<=0:return
        t=np.arange(length)/rate; f=440*2**((midi-69)/12)
        envelope=np.minimum(t/.025,1)*np.exp(-t/(duration*.45))*np.minimum((duration-t)/.09,1).clip(0,1)
        tone=np.sin(2*np.pi*f*t)+.18*np.sin(4*np.pi*f*t)+.06*np.sin(6*np.pi*f*t)
        audio[offset:offset+length]+=volume*tone*envelope
    for bar in range(8):
        chord=progression[bar%len(progression)]
        for index,midi in enumerate((chord[0],chord[1],chord[2],chord[1],chord[0]+12,chord[2],chord[1],chord[2])):
            note(midi,beat*(bar*4+index*.5),beat*1.25,.14 if bright else .10)
        note(chord[0]-12,bar*4*beat,beat*3.8,.13)
        if bright: note(chord[2]+12,(bar*4+2)*beat,beat*1.7,.06)
    ramp=min(rate,len(audio)//4); audio[:ramp]*=np.linspace(0,1,ramp);audio[-ramp:]*=np.linspace(1,0,ramp)
    audio=.75*audio/max(.001,np.max(np.abs(audio)))
    with wave.open(str(path),'wb') as out:
        out.setnchannels(1);out.setsampwidth(2);out.setframerate(rate);out.writeframes((audio*32767).astype('<i2').tobytes())


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',default='config.yaml');args=parser.parse_args()
    jobs=CreatorJobs(Path.cwd(),args.config)
    tracks=[('calm_podcast_original.wav',72,[(60,64,67),(57,60,64),(53,57,60),(55,59,62)],False),('motivation_original.wav',92,[(62,66,69),(59,62,66),(55,59,62),(57,61,64)],True),('gaming_ambient_original.wav',112,[(57,60,64),(53,57,60),(60,64,67),(55,59,62)],True)]
    for filename,tempo,chords,bright in tracks:
        path=jobs.assets/'music'/filename
        if not path.exists(): synthesize(path,tempo,chords,bright)
        print(filename)
    print('Refresh Creator Studio to select the generated tracks. No external recordings used.')
if __name__=='__main__': main()
