"""V3: content, audio, visual activity and lexical distinctiveness fusion.
This is a local heuristic detector, not an embedding or LLM model.
"""
from collections import Counter
import math
import re
import numpy as np
from pipeline.highlight_detection_v2 import HighlightDetectorV2
from pipeline.visual_analysis import VisualAnalyzer


class HighlightDetectorV3(HighlightDetectorV2):
    def __init__(self, config, visual_config=None):
        super().__init__(config)
        self.visual_config=dict(visual_config or {})
        self.visual_weight=float(config.get('visual_weight',.20))
        self.lexical_weight=float(config.get('lexical_weight',.10))
        if not (0<=self.visual_weight<=.5 and 0<=self.lexical_weight<=.3 and self.visual_weight+self.lexical_weight<1):
            raise ValueError('Invalid V3 fusion weights')
        self.visual_times=np.array([]); self.visual_values=np.array([])
        self.word_df=Counter(); self.document_count=0
        self.creator_objective=config.get("creator_objective", "balanced")

    @staticmethod
    def terms(text):
        return set(re.findall(r'\b[^\W\d_]{4,}\b',text.lower()))

    def detect(self, transcript, audio_path, video_path=None):
        self.word_df=Counter(); self.document_count=len(transcript['segments'])
        for segment in transcript['segments']:
            text=segment.get('text') or ' '.join(w.get('word','') for w in segment.get('words',[]))
            self.word_df.update(self.terms(text))
        self.visual_times=np.array([]); self.visual_values=np.array([])
        if video_path is not None and self.visual_config.get('enabled',True):
            # Bound frame count for long-form videos.
            settings=dict(self.visual_config)
            settings['sample_interval']=max(.5,float(settings.get('sample_interval',1)),float(transcript['duration'])/1000)
            # For sparse long-form sampling, avoid decoding every intervening frame.
            # Keep explicit configuration and existing dense sampling behavior.
            settings.setdefault('sparse_seek',settings['sample_interval']>=4)
            try:
                cache=settings.pop('_creator_cache',None)
                if cache:
                    from pathlib import Path
                    from pipeline.creator_edit import fingerprint
                    from pipeline.creator_jobs import read_json,write_json
                    path=Path(cache); key={'sha256':fingerprint(video_path),'settings':settings,'algorithm':2}
                    result=None
                    try:
                        saved=read_json(path)
                        if saved['key']==key and saved['result']['samples']:
                            result=saved['result']; print('[CACHE] Using existing visual analysis')
                    except (OSError,ValueError,KeyError,TypeError): pass
                    if result is None:
                        result=VisualAnalyzer(settings).analyse(video_path)
                        path.parent.mkdir(parents=True,exist_ok=True)
                        write_json(path,{'key':key,'result':result})
                else: result=VisualAnalyzer(settings).analyse(video_path)
                samples=result['samples']
                self.visual_times=np.array([s['timestamp'] for s in samples])
                self.visual_values=np.array([.65*s['normalized_motion']+.2*s['scene_change']+.15*s['motion_spike'] for s in samples])
            except (OSError,RuntimeError,ValueError) as error:
                print('[V3] Visual features unavailable; falling back to audio/text:',type(error).__name__)
        return super().detect(transcript,audio_path)

    def score_window(self,start,end,transcript,audio_features):
        if not self.min_duration<=end-start<=self.max_duration: return None
        clip=super().score_window(start,end,transcript,audio_features)
        if clip is None: return None
        terms=self.terms(clip['transcript']); lex=None
        if terms and self.document_count>1:
            scale=math.log1p(self.document_count)
            lex=float(np.mean([math.log((1+self.document_count)/(1+self.word_df.get(t,0)))/scale for t in terms]))
            lex=max(0,min(1,lex))
        mask=(self.visual_times>=start)&(self.visual_times<end)
        visual=float(self.visual_values[mask].mean()) if mask.any() else None
        features=clip['features']; features['v2_score']=clip['score']
        score=clip['score']
        if visual is not None:
            score+=self.visual_weight*(visual-clip['score']); features['visual_activity']=round(visual,4)
        if lex is not None:
            score+=self.lexical_weight*(lex-clip['score']); features['lexical_distinctiveness']=round(lex,4)
        keywords={"funny": ("laugh","funny","crazy","what","bro"), "motivational": ("change","believe","life","goal","success"), "emotional": ("feel","love","sad","heart","hope"), "informative": ("because","example","explain","reason","learn"), "exciting": ("wow","go","win","insane","unbelievable")}.get(self.creator_objective,())
        if keywords:
            words=set(re.findall(r"\b\w+\b",clip['transcript'].lower()))
            bias=min(.10,.025*len(words.intersection(keywords)))
            score+=bias; features['creator_objective_bias']=round(bias,4)
        clip['score']=round(float(np.clip(score,0,1)),4)
        return clip
