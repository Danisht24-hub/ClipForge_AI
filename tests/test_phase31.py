"""Offline deterministic tests for independent rates and slot coverage."""
from datetime import datetime, timedelta, timezone
from pipeline.lifecycle import choose_slot, scheduled_upload_limits, backlog_status, utc, IST, upload_budget, inspect_future_schedules
from pipeline.source_errors import authentication_required

class Recovery:
    def __init__(self): self.rows=[]
    def get_states(self,state=None): return [r for r in self.rows if state is None or r["state"]==state]

def main():
    cid='UC'+'a'*22
    now=datetime(2026,12,4,0,0,tzinfo=timezone.utc)
    config={'publishing':{'max_uploads_per_day':1,'upload_interval_hours':4},'lifecycle':{'backlog_days':7}}
    assert scheduled_upload_limits(config)==(1,240)
    config['lifecycle'].update(scheduled_uploads_per_day=24,scheduled_upload_interval_minutes=5)
    assert scheduled_upload_limits(config)==(24,5)
    assert upload_budget([now-timedelta(hours=i) for i in range(1,24)],24,5,now)[0] is True
    assert upload_budget([now-timedelta(hours=1)+timedelta(minutes=i) for i in range(24)],24,5,now)[0] is False
    config['lifecycle'].update(scheduled_uploads_per_day=10,scheduled_upload_interval_minutes=5)
    assert scheduled_upload_limits(config)==(10,5)
    assert upload_budget([now-timedelta(minutes=4)],10,5,now)[0] is False
    assert upload_budget([now-timedelta(minutes=5)],10,5,now)[0] is True
    assert upload_budget([now-timedelta(hours=i+1) for i in range(10)],10,5,now)[0] is False
    assert upload_budget([now-timedelta(hours=25)],10,5,now)[0] is True
    for key,value in [('scheduled_uploads_per_day',0),('scheduled_uploads_per_day',25),('scheduled_uploads_per_day',1.5),('scheduled_upload_interval_minutes',float('nan'))]:
        invalid=dict(config,lifecycle=dict(config['lifecycle'],**{key:value}))
        try: scheduled_upload_limits(invalid)
        except ValueError: pass
        else: raise AssertionError('Invalid rate accepted')
    r=Recovery()
    r.rows.append(dict(destination_channel_id='other',publish_at='2026-12-04T04:30:00+00:00',state='completed',schedule_confirmed=1))
    for i in range(21):
        slot=choose_slot(config,r,cid,now); assert slot
        dt=utc(slot).astimezone(IST)
        assert dt.day==4+i//3 and dt.hour==(10,14,18)[i%3]
        r.rows.append(dict(destination_channel_id=cid,publish_at=slot,state='completed',schedule_confirmed=1))
    assert choose_slot(config,r,cid,now) is None
    assert backlog_status(config,r.rows,cid,now)==dict(target=21,reserved=21,confirmed=21,open=0,unconfirmed=0,missed_unconfirmed=0)
    cfg8=dict(config,lifecycle=dict(config['lifecycle'],backlog_days=8))
    r8=Recovery()
    for i in range(24):
        s8=choose_slot(cfg8,r8,cid,now); assert s8
        dt8=utc(s8).astimezone(IST)
        assert dt8.day==4+i//3 and dt8.hour==(10,14,18)[i%3]
        r8.rows.append(dict(destination_channel_id=cid,publish_at=s8,state='completed',schedule_confirmed=1))
    assert choose_slot(cfg8,r8,cid,now) is None
    assert backlog_status(cfg8,r8.rows,cid,now)==dict(target=24,reserved=24,confirmed=24,open=0,unconfirmed=0,missed_unconfirmed=0)
    r.rows[1]['schedule_confirmed']=0
    assert backlog_status(config,r.rows,cid,now)['unconfirmed']==1
    late=datetime(2026,12,4,8,20,tzinfo=timezone.utc) # 13:50 IST
    assert utc(choose_slot(config,Recovery(),cid,late)).astimezone(IST).hour==18
    assert backlog_status(config,r.rows,cid,late)['missed_unconfirmed']==1
    # Read-only remote verification: missing video and mismatched schedule cannot
    # be mistaken for a confirmed future release; original rows remain intact.
    r=Recovery(); slot=choose_slot(config,r,cid,now)
    r.rows=[dict(queue_id=i,destination_channel_id=cid,publish_at=slot,state='completed',schedule_confirmed=1,youtube_video_id=str(i)*11) for i in (1,2,3)]
    class API:
        def videos(self): return self
        def list(self,**kwargs):
            assert kwargs['part']=='snippet,status'
            return self
        def execute(self):
            return {'items':[dict(id='1'*11,snippet={'channelId':cid},status={'uploadStatus':'processed','privacyStatus':'private','publishAt':slot}),dict(id='2'*11,snippet={'channelId':cid},status={'uploadStatus':'processed','privacyStatus':'private','publishAt':'2026-12-05T04:30:00+00:00'})]}
    assert inspect_future_schedules(API(),r,cid,now)==dict(matched=[1],mismatched=[2,3])
    assert all(x['schedule_confirmed']==1 for x in r.rows)
    assert authentication_required('Sign in to confirm you’re not a bot')
    assert authentication_required('Source authentication required')
    assert not authentication_required('Connection timed out')
    print('PASS: independent transport budgets, 21 slots, channel isolation, missed-slot skipping, coverage, authentication classification')

if __name__=='__main__': main()
