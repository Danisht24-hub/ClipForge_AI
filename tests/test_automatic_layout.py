"""Offline regression: mixed streamer footage must not become a fake facecam."""
from copy import deepcopy
import yaml
import sqlite3
from contextlib import closing
import tempfile
from tools.hold_unreviewed_backlog import hold
from pathlib import Path
from pipeline.automation_policy import enforce
from pipeline.creator_settings import normalize, apply_settings
from pipeline.automation_ui import source_entry
from pipeline.vertical_layout import VerticalLayout
from pipeline.creative_editor import CreativeVideoEditor

ROOT=Path(__file__).resolve().parents[1]
def main():
    baseline=yaml.safe_load((ROOT/'config.example.yaml').read_text(encoding='utf-8'))
    for raw in ({'category':'gaming'}, {'category':'gaming','layout':'gaming_split','auto_facecam':True}, {'category':'irl','layout':'gaming_split'}):
        c=deepcopy(baseline)
        apply_settings(c,normalize(raw)); enforce(c,'mixed_source')
        assert c['creator_job']['layout']==c['layout']['mode']=='blurred_background'
        assert 'facecam' not in c['creator_job'] and 'auto_facecam' not in c['creator_job']
        assert c['_automation_clip_range']==[30,60]
        graph=VerticalLayout(c).build_filter()
        assert 'force_original_aspect_ratio=decrease' in graph and '[foreground]' in graph and 'vstack' not in graph
    for layout in ('smart_crop','blurred_background','original','center_crop'):
        c=deepcopy(baseline); apply_settings(c,normalize({'category':'irl','layout':layout})); enforce(c)
        assert c['creator_job']['layout']==c['layout']['mode']==layout
    c=deepcopy(baseline); c['layout']['mode']='gaming_split'; enforce(c); assert c['layout']['mode']=='blurred_background'
    raw=dict(source_id='mixed',source_name='Authorized fixture',source_channel='UC'+'b'*22,source_category='gaming',enabled='yes',reuse_authorized='yes')
    for requested in ('auto','gaming_split'):
        _,t=source_entry(dict(raw,layout=requested)); assert t['layout']=='blurred_background'
    c=deepcopy(baseline); apply_settings(c,normalize({'category':'gaming','layout':'gaming_split'}))
    assert CreativeVideoEditor(c).creative['layout']=='gaming_split' # manual path unchanged
    with tempfile.TemporaryDirectory() as tmp:
        db=Path(tmp)/'fixture.db'
        with closing(sqlite3.connect(db)) as con, con:
            con.executescript("""CREATE TABLE publishing_queue(id INTEGER PRIMARY KEY,channel_id TEXT,status TEXT,youtube_video_id TEXT,attempts INTEGER,updated_at TEXT);
            CREATE TABLE upload_recovery(queue_id INTEGER PRIMARY KEY);
            INSERT INTO publishing_queue VALUES(1,'default','approved',NULL,0,''),(2,'default','uploaded','video',1,''),(3,'podcast','approved',NULL,0,''),(4,'default','approved',NULL,1,''),(5,'default','approved',NULL,0,'');
            INSERT INTO upload_recovery VALUES(5);""")
        assert hold(db,'default')==[1] and hold(db,'default',True)==[1] and hold(db,'default',True)==[]
        with closing(sqlite3.connect(db)) as con, con:
            assert con.execute('SELECT status FROM publishing_queue ORDER BY id').fetchall()==[('pending_review',),('uploaded',),('approved',),('approved',),('approved',)]
    print('PASS: old/new automatic gaming templates, safe full-frame layout, manual split preservation and duration policy')
if __name__=='__main__': main()
