"""Opt-in creative rendering. No changes to legacy rendering unless selected."""
import math
import subprocess
from pathlib import Path
from pipeline.video_editor import VideoEditor
from pipeline.smart_reframe import ReframePlan, crop_filter

LAYOUTS = ('blurred_background', 'gaming_split', 'center_crop', 'smart_crop', 'original')

def region(value):
    v = tuple(float(x) for x in (value.split(',') if isinstance(value,str) else value))
    if len(v)!=4 or not all(math.isfinite(x) for x in v): raise ValueError('Use four normalized coordinates x,y,w,h')
    x,y,w,h=v
    if min(x,y)<0 or min(w,h)<.02 or x+w>1.000001 or y+h>1.000001: raise ValueError('Facecam region must fit inside input')
    return v

def layout_for(mode,width,height,facecam=None,split=.35):
    if mode=='center_crop': return crop_filter(ReframePlan(((0.,.5),),.8),width,height)
    if mode!='gaming_split': return None
    x,y,w,h=region(facecam)
    split=float(split)
    if not .2<=split<=.5: raise ValueError('Facecam split must be 20–50%')
    top=int(height*split)//2*2; bottom=height-top
    def fit(h): return f'scale={width}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1'
    return (f'[0:v]split=2[face][game];[face]crop=w=trunc(iw*{w}/2)*2:h=trunc(ih*{h}/2)*2:x=iw*{x}:y=ih*{y},'+fit(top)+'[top];[game]'+fit(bottom)+'[bottom];[top][bottom]vstack=inputs=2[vertical]')

class CreativeVideoEditor(VideoEditor):
    def __init__(self,config):
        super().__init__(config); self.creative=config['creator_job']
    def estimate_reframe(self,video_path,start,duration,width,height):
        # Prefer the project's existing YuNet model on OpenCV builds without Haar support.
        from pipeline.creator_tracking import yunet_plan
        path=self.config.get('layout',{}).get('yunet_model')
        try:
            plan=yunet_plan(video_path,start,duration,width,height,path)
            if plan is not None: return plan
        except Exception as exc:
            print('[CREATOR] YuNet unavailable:',type(exc).__name__)
        try: return super().estimate_reframe(video_path,start,duration,width,height)
        except Exception: return None
    def build_command(self,video_path,start,duration,subtitle_path,output_path,encoder,layout_filter=None):
        mode=self.creative['layout']; w=self.video_config['width']; h=self.video_config['height']
        facecam=self.creative.get('facecam')
        if mode=='gaming_split' and self.creative.get('auto_facecam'):
            from pipeline.creator_tracking import corner_facecam
            try:
                estimate=corner_facecam(video_path,start,duration,self.config.get('layout',{}).get('yunet_model'))
            except Exception:
                estimate=None
            if estimate is not None:
                facecam=estimate
                print('[CREATOR] Stable corner face region estimated')
            else:
                print('[CREATOR] Facecam estimate unavailable; using manual region')
        layout_filter=layout_for(mode,w,h,facecam,self.creative.get('split',.35)) or layout_filter
        command=super().build_command(video_path,start,duration,subtitle_path,output_path,encoder,layout_filter)
        if not self.creative.get('captions',True):
            i=command.index('-filter_complex')+1
            graph=command[i].split(';[vertical]ass=',1)
            if self.config.get('_inline_watermark') and ';[1:v]' in graph[1]:
                command[i]=graph[0]+';[1:v]'+graph[1].split(';[1:v]',1)[1].replace('[final][wm]','[vertical][wm]')
            else:
                command[i]=graph[0]; command[command.index('-map')+1]='[vertical]'
        return command
    def render_clip(self,video_path,transcript,highlight,output_directory):
        result=super().render_clip(video_path,transcript,highlight,output_directory)
        mode=self.creative['layout']
        if mode in ('gaming_split','center_crop'): result['layout']=mode
        music=self.creative.get('music'); outro=self.creative.get('outro')
        has_sfx=bool(self.creative.get('sfx')); has_memes=bool(self.creative.get('memes'))
        if self.creative.get('brand') and not outro:
            from pipeline.creator_brand import build_outro
            directory=Path(output_directory)/'brand'; directory.mkdir(parents=True,exist_ok=True)
            outro=str(build_outro(Path(self.creative['brand']),directory,self.video_config))
            self.creative['outro']=outro
        if music or outro or has_sfx or has_memes:
            path=Path(result['video']); temp=path.with_name(path.stem+'_creative.tmp.mp4')
            try:
                finish(path,temp,self.creative,self.video_config)
                temp.replace(path)
            finally: temp.unlink(missing_ok=True)
            result['rendered_duration']=probe_duration(path)
        return result

def probe_duration(path):
    return float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=nw=1:nk=1',str(path)],text=True,timeout=30).strip())

def has_audio(path):
    return bool(subprocess.check_output(['ffprobe','-v','error','-select_streams','a:0','-show_entries','stream=index','-of','csv=p=0',str(path)],text=True,timeout=30).strip())

def finish(path,out,settings,video):
    """Mix licensed music/SFX and append a supplied branded MP4; normalize streams."""
    w,h,fps=(int(video[k]) for k in ('width','height','fps')); dur=probe_duration(path)
    if not 0<dur<=600: raise ValueError('Invalid rendered duration')
    music,outro=settings.get('music'),settings.get('outro'); gain=float(settings.get('music_volume',.10))
    if not 0<=gain<=.3: raise ValueError('Music volume must be 0–30%')
    raw_sfx = settings.get('sfx') or []
    sfx_list = []
    for item in raw_sfx[:6]:
        if not isinstance(item, dict) or not item.get('path'): continue
        p = Path(item['path'])
        at = float(item.get('at', 0.0)); vol = float(item.get('volume', 0.22))
        if p.is_file() and 0.0 <= at < max(0.0, dur - 0.1) and 0.0 < vol <= 0.5:
            sfx_list.append((str(p), at, vol))
    raw_memes = settings.get('memes') or []
    meme_list = []
    for item in raw_memes[:2]:
        if not isinstance(item, dict) or not item.get('path'): continue
        p = Path(item['path'])
        at = float(item.get('at', 0.0)); mdur = float(item.get('duration', 1.8)); trim_s = float(item.get('trim_start', 0.0))
        vol = float(item.get('volume', 0.42)); gs = bool(item.get('greenscreen', False))
        if p.is_file() and 0.0 <= at < max(0.0, dur - 0.8) and 0.8 <= mdur <= 3.5 and trim_s >= 0.0:
            meme_list.append((str(p), at, trim_s, min(mdur, max(0.8, dur - at - 0.2)), vol, gs, has_audio(p)))
    cmd=['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-y','-i',str(path)]; filters=[]; n=1
    if music: cmd+=['-stream_loop','-1','-i',str(music)]; mi=n; n+=1
    if outro: cmd+=['-i',str(outro)]; oi=n; n+=1; od=probe_duration(outro)
    if outro and not .1<=od<=10: raise ValueError('Outro must be 0.1–10 seconds')
    sfx_inputs = []
    for sp, at, vol in sfx_list:
        cmd += ['-i', sp]; sfx_inputs.append((n, at, vol)); n += 1
    meme_inputs = []
    for mp, at, trim_s, mdur, vol, gs, m_has_a in meme_list:
        cmd += ['-ss', f'{trim_s:.2f}', '-t', f'{mdur:.2f}', '-i', mp]
        meme_inputs.append((n, at, mdur, vol, gs, m_has_a)); n += 1
    def audio(i,d,label,source):
        prefix=f'[{i}:a]' if has_audio(source) else 'anullsrc=r=48000:cl=stereo,'
        voice_polish = (
            'highpass=f=85,bass=g=2:f=110:w=0.6,treble=g=2.5:f=5500:w=0.7,'
            'acompressor=threshold=-20dB:ratio=2.8:attack=12:release=140:makeup=1.5,alimiter=limit=0.96,'
            if (label == 'speech' and not settings.get('skip_voice_polish')) else ''
        )
        filters.append(prefix+f'aresample=48000,aformat=channel_layouts=stereo,{voice_polish}apad,atrim=duration={d},asetpts=PTS-STARTPTS[{label}]')
    audio(0,dur,'speech',path); a='speech'
    sfx_labels = []
    for idx, (si, at, vol) in enumerate(sfx_inputs):
        ms = max(0, int(round(at * 1000)))
        lbl = f'sfx{idx}'
        filters.append(
            f'[{si}:a]aresample=48000,aformat=channel_layouts=stereo,volume={vol},'
            f'afade=t=out:st=1.95:d=0.15,atrim=duration=2.10,adelay={ms}|{ms},apad,atrim=duration={dur},asetpts=PTS-STARTPTS[{lbl}]'
        )
        sfx_labels.append(f'[{lbl}]')
    meme_audio_labels = []
    for idx, (mei, at, mdur, vol, _gs, m_has_a) in enumerate(meme_inputs):
        if not m_has_a or vol <= 0.0:
            continue
        ms = max(0, int(round(at * 1000)))
        lbl = f'ma{idx}'
        filters.append(
            f'[{mei}:a]aresample=48000,aformat=channel_layouts=stereo,volume={vol},'
            f'afade=t=in:d=0.05,afade=t=out:st={max(0,mdur-0.12):.2f}:d=0.12,'
            f'atrim=duration={mdur:.2f},adelay={ms}|{ms},apad,atrim=duration={dur},asetpts=PTS-STARTPTS[{lbl}]'
        )
        meme_audio_labels.append(f'[{lbl}]')
    extra_audio = sfx_labels + meme_audio_labels
    if music:
        filters.append(f'[{mi}:a]aresample=48000,aformat=channel_layouts=stereo,volume={gain},atrim=duration={dur},afade=t=in:d=0.5,afade=t=out:st={max(0,dur-.7)}:d=0.7,asetpts=PTS-STARTPTS[music]')
        filters.extend(['[speech]asplit=2[voice][key]','[music][key]sidechaincompress=threshold=0.045:ratio=2.4:attack=15:release=200[ducked]'])
        inputs_mix = '[voice][ducked]' + ''.join(extra_audio)
        filters.append(f'{inputs_mix}amix=inputs={2 + len(extra_audio)}:duration=first:normalize=0,alimiter=limit=0.95[mixed]')
        a='mixed'
    elif extra_audio:
        inputs_mix = '[speech]' + ''.join(extra_audio)
        filters.append(f'{inputs_mix}amix=inputs={1 + len(extra_audio)}:duration=first:normalize=0,alimiter=limit=0.95[mixed]')
        a='mixed'
    v_cur = '0:v'
    if meme_inputs:
        meme_pos = str(settings.get('meme_position') or 'top').strip().lower()
        if meme_pos == 'lower':
            card_w = max(120, int(w * 0.52) // 2 * 2)
            card_x = '(W-w)/2'
            card_y = max(40, int(h * 0.44))
        elif meme_pos == 'corner':
            card_w = max(100, int(w * 0.36) // 2 * 2)
            card_x = f'W-w-{max(16, int(w * 0.03))}'
            card_y = max(32, int(h * 0.08))
        else:
            card_w = max(120, int(w * 0.68) // 2 * 2)
            card_x = '(W-w)/2'
            card_y = max(40, int(h * 0.125))
        card_h = max(80, int(card_w * 9 / 16) // 2 * 2)
        for idx, (mei, at, mdur, _vol, gs, _has_a) in enumerate(meme_inputs):
            mv_lbl = f'mv{idx}'
            nxt_v = f'vm{idx}'
            key_fx = ',chromakey=0x00E400:0.28:0.12' if gs else ''
            filters.append(
                f'[{mei}:v]fps={fps},scale={card_w}:{card_h}:force_original_aspect_ratio=decrease:force_divisible_by=2,'
                f'pad={card_w}:{card_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=rgba{key_fx},'
                f'setpts=PTS-STARTPTS+{at:.2f}/TB[{mv_lbl}]'
            )
            filters.append(
                f"[{v_cur}][{mv_lbl}]overlay={card_x}:{card_y}:eof_action=pass:enable='between(t,{at:.2f},{at+mdur:.2f})'[{nxt_v}]"
            )
            v_cur = nxt_v
    if outro:
        def normalize(src_pad,label): filters.append(f'[{src_pad}]fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setpts=PTS-STARTPTS[{label}]')
        normalize(v_cur,'v0'); normalize(f'{oi}:v','v1'); audio(oi,od,'a1',outro)
        filters.append(f'[v0][{a}][v1][a1]concat=n=2:v=1:a=1[v][a]'); maps=['-map','[v]','-map','[a]']
        enc=['-c:v','libx264','-threads','2','-preset',str(video.get('cpu_preset','fast')),'-crf',str(video.get('cpu_crf',20))]
    elif v_cur != '0:v':
        filters.append(f'[{v_cur}]format=yuv420p[vout]')
        maps=['-map','[vout]','-map',f'[{a}]']
        enc=['-c:v','libx264','-threads','2','-preset',str(video.get('cpu_preset','fast')),'-crf',str(video.get('cpu_crf',20))]
    else: maps=['-map','0:v:0','-map',f'[{a}]']; enc=['-c:v','copy']
    base_tail=['-filter_complex_threads','2','-filter_complex',';'.join(filters)]+maps
    out_tail=['-c:a','aac','-b:a','192k','-movflags','+faststart',str(out)]
    from pipeline.process_containment import ffmpeg_timeout
    from pipeline.video_editor import _REAL_UNAVAILABLE_ENCODERS
    timeout = ffmpeg_timeout(duration_seconds=dur + (od if outro else 0), factor=12.0, overhead=600, min_seconds=900, max_seconds=7200)
    real_sub = getattr(subprocess.run, '__module__', '') == 'subprocess'
    if (outro or meme_inputs) and video.get('encoder')=='h264_nvenc' and not (real_sub and 'h264_nvenc' in _REAL_UNAVAILABLE_ENCODERS):
        try:
            nvenc=['-c:v','h264_nvenc','-preset',str(video.get('gpu_preset','p4')),'-cq',str(video.get('gpu_cq',21))]
            subprocess.run(cmd+base_tail+nvenc+out_tail,check=True,timeout=timeout)
            return
        except subprocess.CalledProcessError:
            if real_sub: _REAL_UNAVAILABLE_ENCODERS.add('h264_nvenc')
    subprocess.run(cmd+base_tail+enc+out_tail,check=True,timeout=timeout)
