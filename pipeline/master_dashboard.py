"""Loopback-only profile controller; each channel uses its original dashboard and workers."""
import argparse
import hmac
import html
import json
import os
import secrets
import signal
import sqlite3
import threading
import time
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs
import yaml
from pipeline.application_lock import ApplicationLock
from pipeline.channel_profiles import create_profile, NAME, normalize_name
from pipeline import channel_lifecycle as cl
from pipeline import source_transfer as st
from pipeline import privacy_controls as pc
from pipeline import privacy_consent as consent
from contextlib import ExitStack
from pipeline.dashboard import Dashboard, make_handler
from pipeline.dashboard_ux import CSS, MASTER_JS, ACTION_JS, worker_status
from pipeline.channel_connection import start_verification, connection_status, verified_destination
from pipeline.channel_details import details
from pipeline.youtube_schedule_status import ScheduleSnapshot
from pipeline.workspace_auth import WorkspaceAuth, validate_profiles


def profile_configs(root):
    return {n:p for n,p in cl.configurations(root).items() if p.name=='config.yaml'}


def check_isolation(configs):
    used={}; destinations={}; ig_destinations={}
    specs=[('source_monitor','database_path','database/source_registry.db'),('source_monitor','sources_file','sources.yaml'),('processing','database_path','database/processing_queue.db'),('processing','workspace_directory','data/processing'),('publishing','database_path','database/publishing_queue.db'),('publishing','storage_directory','output/publishing_store'),('publishing','worker_lock','database/publishing_worker.lock'),('orchestrator','instance_lock','database/orchestrator.lock'),('orchestrator','state_file','database/orchestrator_state.json'),('youtube','token_path','credentials/token.json')]
    for name,path in configs.items():
        c=yaml.safe_load(path.read_text(encoding='utf-8-sig')); pub=c.get('publishing',{}); yt=c.get('youtube',{}); ig=c.get('instagram',{})
        if pub.get('channel_id','default')!=name: raise ValueError(f'Profile identity mismatch: {name}')
        cid=yt.get('expected_channel_id')
        if cid:
            if cid in destinations: raise ValueError('Duplicate destination channel across profiles')
            destinations[cid]=name
        ig_uid=str(ig.get('ig_user_id') or '').strip() if isinstance(ig,dict) and ig.get('enabled') is True else ''
        if ig_uid:
            if ig_uid in ig_destinations: raise ValueError('Duplicate destination Instagram account across profiles')
            ig_destinations[ig_uid]=name
        for group,key,default in specs:
            p=os.path.normcase(str(Path(c.get(group,{}).get(key,default)).resolve()))
            if p in used and used[p]!=name: raise ValueError(f'Shared {group}.{key} across profiles')
            used[p]=name
        if isinstance(ig, dict):
            for key in ('token_path', 'worker_lock'):
                if ig.get(key):
                    p=os.path.normcase(str(Path(ig[key]).resolve()))
                    if p in used and used[p]!=name: raise ValueError(f'Shared instagram.{key} across profiles')
                    used[p]=name
    return True


def update_config(app,change):
    from pipeline.automation_ui import write_yaml, refresh
    from contextlib import ExitStack
    with app.control_lock,ExitStack() as stack:
        app._cleanup_exited()
        if app.child or app.original!=app.config_path.read_bytes(): raise ValueError('Stop this profile and refresh its configuration first')
        locks = [app.orch.get('instance_lock','database/orchestrator.lock'),app.pub.get('worker_lock','database/publishing_worker.lock'),app.root/'data'/'creator_jobs'/'creator.lock']
        if app.config.get('instagram',{}).get('worker_lock'):
            locks.append(app.config['instagram']['worker_lock'])
        for lock in locks:
            stack.enter_context(ApplicationLock(lock))
        c=yaml.safe_load(app.original.decode('utf-8-sig')); change(c); write_yaml(app.config_path,c); refresh(app,c)


class Master:
    def __init__(self,root,port=8772):
        self.root=Path(root).resolve(); self.port=port; self.apps={}; self.servers={}; self.schedule_snapshots={}; self.token=secrets.token_urlsafe(32); self.lock=threading.RLock(); self.message=''; self.desired=set(); self.restart_after={}; self.restart_delay={}; self.shutdown_event=threading.Event(); self.next_port=port+1; self.request_gates={}; self.retention_next=0; self.authorization_check_next=time.monotonic()+3600
        self.workspace_auth = WorkspaceAuth.load(self.root)
        try: self.refresh()
        except BaseException:
            self.close(); raise
        self.supervisor=threading.Thread(target=self.supervise,daemon=True,name='clipforge-master-watchdog')
        self.supervisor.start()
    def supervise(self):
        while not self.shutdown_event.wait(10):
            with self.lock:
                if time.monotonic() >= self.retention_next:
                    self.retention_next = time.monotonic()+3600
                    self.maintain_archived_caches()
                if time.monotonic() >= self.authorization_check_next:
                    self.authorization_check_next=time.monotonic()+3600
                    self.revalidate_local_profiles()
                for name in list(self.desired):
                    app=self.apps.get(name)
                    if app is None: continue
                    with app.control_lock:
                        app._cleanup_exited()
                        running=app.child is not None
                    now=time.monotonic()
                    if running:
                        if now-self.restart_after.get(name,now)>300: self.restart_delay[name]=15
                        continue
                    if now<self.restart_after.get(name,0): continue
                    delay=self.restart_delay.get(name,15)
                    try:
                        app.start()
                        logging.getLogger(__name__).warning('Restarted profile %s after unexpected exit',name)
                    except (OSError,ValueError,RuntimeError) as exc:
                        logging.getLogger(__name__).warning('Profile %s restart deferred: %s',name,type(exc).__name__)
                    self.restart_after[name]=now+delay
                    self.restart_delay[name]=min(300,delay*2)
    def revalidate_local_profiles(self):
        # Even without an open browser, reconfirm a local-file profile's grant
        # periodically while Master is running. Never open interactive consent.
        from pipeline.local_source_policy import local_only
        for app in list(self.apps.values()):
            try:
                if local_only(app.config) and consent.allowed(app.config) and not getattr(app,'oauth_running',False):
                    start_verification(app,interactive=False)
            except (RuntimeError,ValueError,OSError):
                logging.getLogger(__name__).warning('Periodic authorization check deferred')

    def maintain_archived_caches(self):
        from pipeline.compliance_maintenance import maintain_profile, prune_orphan_analytics
        try:
            configs=cl.configurations(self.root);check_isolation(configs)
            for name,path in configs.items():
                if path.name!='config.archived.yaml' or name in self.apps: continue
                c=cl.read_config(path)
                try:
                    locks={cl.local_path(self.root,c.get('orchestrator',{}).get('instance_lock','database/orchestrator.lock')),
                           cl.local_path(self.root,c.get('publishing',{}).get('worker_lock','database/publishing_worker.lock'))}
                    with ExitStack() as stack:
                        for lock in sorted(locks,key=str): stack.enter_context(ApplicationLock(lock))
                        maintain_profile(self.root,name,c,configs)
                        prune_orphan_analytics(self.root,name,c,configs)
                except (RuntimeError,ValueError,OSError,sqlite3.Error) as exc:
                    logging.getLogger(__name__).warning('Archived cache maintenance deferred for %s: %s',name,type(exc).__name__)
        except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
            logging.getLogger(__name__).warning('Archived cache maintenance skipped: %s',type(exc).__name__)
    def refresh(self):
        with self.lock:
            configs=profile_configs(self.root); check_isolation(cl.configurations(self.root))
            if self.workspace_auth is not None: validate_profiles(self.root, cl.configurations(self.root))
            for name,path in configs.items():
                if name in self.apps: continue
                app=Dashboard(self.root,path,True)
                app.workspace_auth = self.workspace_auth
                app.master_url=f"http://127.0.0.1:{self.port}/"
                app.master_control=lambda action,n=name: self.action({"action":action,"profile":n})
                # Stable while this master is alive, no port sharing.
                port=self.next_port; self.next_port+=1
                gate=threading.RLock(); self.request_gates[name]=gate
                base=make_handler(app)
                def guarded_handler(base,gate,app):
                    class Guarded(base):
                        def _release_gate(self):
                            if getattr(self,'_gate_held',False):
                                self._gate_held=False
                                gate.release()
                        def do_GET(self):
                            gate.acquire()
                            self._gate_held=True
                            try:
                                if getattr(app,'retired',False): return self.reply(410,'Profile archived')
                                return super().do_GET()
                            finally:
                                self._release_gate()
                        def do_POST(self):
                            gate.acquire()
                            self._gate_held=True
                            try:
                                if getattr(app,'retired',False): return self.reply(410,'Profile archived')
                                return super().do_POST()
                            finally:
                                self._release_gate()
                    return Guarded
                handler=guarded_handler(base,gate,app)
                for _ in range(100):
                    try: server=ThreadingHTTPServer(('127.0.0.1',port),handler); break
                    except OSError:
                        port=self.next_port; self.next_port+=1
                else: raise RuntimeError('No free profile dashboard port')
                self.apps[name]=app; self.servers[name]=server; self.schedule_snapshots[name]=ScheduleSnapshot()
                threading.Thread(target=server.serve_forever,daemon=True).start()
                start_verification(app,interactive=False)
    def action(self,raw):
        with self.lock:
            action=raw.get('action'); name=raw.get('profile','')
            if self.workspace_auth is not None and action in ('start','start_all','resume','create','restore','source_transfer'):
                validate_profiles(self.root,cl.configurations(self.root))
            if action in ('archive','restore','delete'):
                return self.lifecycle(action,name,raw)
            if action in ('privacy_ack','privacy_inventory','privacy_disconnect','privacy_withdraw'):
                return self.privacy_action(action,name,raw)
            if action=='source_transfer':
                return self.transfer_sources(raw)
            if action=='create':
                name=normalize_name(name)
                check_isolation(cl.configurations(self.root))
                from pipeline.automation_ui import channel_id
                niche=raw.get('niche','podcast'); cid=channel_id(raw.get('channel',''))
                if niche not in ('gaming','podcast','mixed'): raise ValueError('Invalid niche')
                template=yaml.safe_load((self.root/'config.example.yaml').read_text(encoding='utf-8'))
                if 'default' in self.apps:
                    base=self.apps['default'].config
                    for key in ('transcription','video','subtitles','visual_analysis'):
                        if key in base: template[key]=base[key].copy()
                template['editing_v12']={'enabled':True,'pause_uploads':True,'niche':niche,'require_manual_review':False}
                private_sources=raw.get('private_sources')=='yes'
                create_profile(self.root,name,cid,template,require_consent=True,private_sources=private_sources); self.refresh(); return f'Created {name}. Read and acknowledge Privacy & data controls before connecting or starting automation. '+('Authorized YouTube-source mode selected.' if private_sources else 'Local-file mode selected; private development profiles can enable authorized YouTube sources in Edit sources.')
            if action in ('stop_all', 'shutdown_master'):
                self.desired.clear()
                apps = list(self.apps.values())
                if len(apps) > 1:
                    import concurrent.futures
                    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(apps))) as pool:
                        list(pool.map(lambda a: a.stop(), apps))
                else:
                    for app in apps: app.stop()
                if action == 'shutdown_master':
                    return 'Master shutting down cleanly; enabled workers stopped.'
                return 'Stopped master-owned orchestrators. YouTube schedules already confirmed remain active.'
            if action=='start_all':
                check_isolation(cl.configurations(self.root)); errors=[]
                for name,app in self.apps.items():
                    if app.orch.get('enabled') is not True: continue
                    try:
                        app.start(); self.desired.add(name); self.restart_after[name]=time.monotonic()+15
                    except (ValueError,RuntimeError,OSError) as exc: errors.append(f'{name}: {exc}')
                return 'Start requested for enabled profiles. '+('; '.join(errors) if errors else 'Check each dashboard status.')
            if name not in self.apps: raise ValueError('Unknown profile')
            app=self.apps[name]
            if action=='refresh_schedules':
                self.schedule_snapshots[name].poll(app,force=True)
                return 'YouTube schedule check requested (120-second refresh cooldown). '
            if action=='check_oauth': return start_verification(app,interactive=False)
            if action=='start':
                check_isolation(cl.configurations(self.root)); result=app.start(); self.desired.add(name); self.restart_after[name]=time.monotonic()+15; return result
            if action=='stop':
                self.desired.discard(name); return app.stop()
            if action in ('pause','resume'):
                if action=='resume' and raw.get('confirm')!='yes': raise ValueError('Explicit preview/review confirmation required')
                def change(c):
                    opts=c.setdefault('editing_v12',{}); opts['enabled']=True; opts['pause_uploads']=action=='pause'
                    if action=='resume':
                        consent.require(c)
                        from pipeline.automation_policy import publishing_privacy
                        publishing_privacy(c)
                        if not c.get('youtube',{}).get('expected_channel_id'): raise ValueError('Configure destination first')
                        if c.get('publishing',{}).get('auto_upload') and not verified_destination(app): raise ValueError('Wait for saved OAuth verification or check the connection first')
                # Change only the gate while running. Other settings still require Stop.
                from pipeline.automation_ui import write_yaml,refresh
                with app.control_lock:
                    if app.original!=app.config_path.read_bytes(): raise ValueError('Configuration changed; refresh Master Control first')
                    c=yaml.safe_load(app.original.decode('utf-8-sig')); change(c)
                    write_yaml(app.config_path,c); refresh(app,c)
                return 'Upload gate '+('paused; an in-flight upload may finish' if action=='pause' else 'released for eligible clips')
            raise ValueError('Unknown action')
    def privacy_action(self,action,name,raw):
        if name not in self.apps: raise ValueError('Choose an active (not archived) profile')
        app=self.apps[name]; configs=cl.configurations(self.root)
        check_isolation(configs)
        if action=='privacy_inventory': return pc.inventory(self.root,app.config)
        if raw.get('confirm')!='yes': raise ValueError('Explicit confirmation required')
        if action=='privacy_disconnect' and raw.get('disconnect_name')!=name: raise ValueError('Type the exact profile name')
        gate=self.request_gates[name]
        if not gate.acquire(blocking=False): raise ValueError('Profile dashboard is busy; retry after its action finishes')
        try:
            with app.control_lock:
                app._cleanup_exited()
                if app.child or getattr(app,'oauth_running',False) or self.schedule_snapshots[name].busy:
                    raise ValueError('Stop this profile and wait for connection/schedule checks to finish')
                path=configs[name]
                if app.original!=path.read_bytes(): raise ValueError('Profile changed; restart Master first')
                c=cl.read_config(path)
                with cl.idle_guard(self.root,c):
                    from pipeline.automation_ui import write_yaml,refresh
                    if action=='privacy_ack':
                        pc.acknowledge(c);write_yaml(path,c);refresh(app,c)
                        return 'Local privacy notice acknowledged. Check saved connection and explicitly resume uploads when ready.'
                    if action=='privacy_withdraw':
                        consent.withdraw(c);write_yaml(path,c);refresh(app,c)
                        self.desired.discard(name);self.restart_after.pop(name,None);self.restart_delay.pop(name,None)
                        app.verified_channel=None;app._oauth_binding=None;app.oauth_state='consent_required';app.oauth_message=consent.REQUIRED_MESSAGE
                        self.schedule_snapshots[name]=ScheduleSnapshot()
                        return 'Acknowledgement withdrawn. New operational work blocked; uploads paused. Existing data, credentials and remote schedules retained.'
                    token,playlist,receipt=pc.disconnect_paths(self.root,app,configs)
                    from pipeline.compliance_maintenance import checked_db, erase_authorized_analytics
                    checked_db(self.root,name,c,configs)
                    # Persist the safe gate before any credential removal, including a partial failure.
                    c.setdefault('editing_v12',{})['pause_uploads']=True
                    write_yaml(path,c);refresh(app,c)
                    self.desired.discard(name);self.restart_after.pop(name,None);self.restart_delay.pop(name,None)
                    app.verified_channel=None;app._oauth_binding=None;app.oauth_title=None;app.oauth_checked_at=None
                    app.oauth_state='not_connected';app.oauth_message='Local connection cleared; reconnect to authorize again.'
                    self.schedule_snapshots[name]=ScheduleSnapshot()
                    try:
                        erase_authorized_analytics(self.root,name,c,configs)
                        from pipeline.token_store import acquire_token_lock
                        from pipeline.youtube_schedule_status import clear_scan_cache
                        with acquire_token_lock(token), acquire_token_lock(playlist):
                            token.unlink(missing_ok=True);playlist.unlink(missing_ok=True);receipt.unlink(missing_ok=True)
                        clear_scan_cache(c.get('youtube',{}).get('expected_channel_id'))
                        if c.get('oauth_grant_review_required') is True:
                            c.pop('oauth_grant_review_required')
                            write_yaml(path,c);refresh(app,c)
                    except (OSError,sqlite3.Error,ValueError) as exc:
                        raise ValueError('Uploads paused; local disconnect incomplete. Close programs using the database/credentials and retry.') from exc
                    return 'Disconnected locally. Uploads paused; saved upload/playlist tokens and identity receipt removed. Cached analytics removed. Remote authorization, videos, schedules and job history are unchanged.'
        finally: gate.release()
    def transfer_sources(self,raw):
        name=raw.get('profile'); target=raw.get('destination')
        if raw.get('confirm')!='yes': raise ValueError('Confirm source transfer')
        if name==target or name not in self.apps or target not in self.apps:
            raise ValueError('Choose two different active (not archived) profiles')
        configs=cl.configurations(self.root); check_isolation(configs)
        names=sorted((name,target)); cfg={}
        # Acquire request gates without waiting: profile handlers may be waiting for master.lock.
        with ExitStack() as stack:
            for n in names:
                gate=self.request_gates[n]
                if not gate.acquire(blocking=False): raise ValueError('Profile dashboard busy; retry after its action finishes')
                stack.callback(gate.release)
            for n in names:
                app=self.apps[n];stack.enter_context(app.control_lock);app._cleanup_exited()
                if app.child or getattr(app,'oauth_running',False) or self.schedule_snapshots[n].busy:
                    raise ValueError('Stop both affected profiles and wait for connection/schedule checks')
                if app.original!=configs[n].read_bytes(): raise ValueError('Profile changed; restart Master first')
                cfg[n]=cl.read_config(configs[n])
            locks=set().union(*(cl.lock_paths(self.root,cfg[n]) for n in names))
            for p in sorted(locks,key=str): stack.enter_context(ApplicationLock(p))
            # Both dashboard gates, both control locks, and all worker locks are
            # held here. Recover abandoned processing leases just as archive does.
            # Never reset a fresh lease or an unresolved upload.
            recovered=[]
            for n in names:
                recovered.extend(cl.recover_abandoned(self.root,cfg[n]))
                try:
                    cl.check_idle(self.root,cfg[n])
                except ValueError as exc:
                    if 'processing job is still recorded as running' in str(exc):
                        timeout=cfg[n].get('processing',{}).get('stale_job_timeout_seconds',180)
                        raise ValueError(f'{n}: processing job is still recorded as running. Keep both profiles stopped; retry after the {timeout}-second stale heartbeat window. Fresh or invalid heartbeat records are not reset.') from exc
                    raise
            # Do not write to a file shared through a hardlink with a third profile.
            paths={n:st.source_file(self.root,cl.read_config(p)) for n,p in configs.items() if p.name!='config.deleting.yaml'}
            for n in names:
                for other,p in paths.items():
                    if n!=other and paths[n].samefile(p): raise ValueError('Source file shared across profiles')
            result=st.transfer(self.root,cfg[name],cfg[target],raw.get('source_id'),raw.get('mode'),raw.get('snapshot'))
        return (f"Source transfer: {result['added']} added to {target}, {result['existing']} already present, "
                f"{result['disabled']} disabled in {name}. Imported sources need reuse authorization and enabling in destination settings. Existing jobs, uploads and history stay in their original profiles."
                + (f" Recovered {len(recovered)} abandoned processing job(s)." if recovered else ""))

    def transfer_panel(self,e):
        forms=[]
        for name,app in self.apps.items():
            others=[n for n in self.apps if n!=name]
            if not others: continue
            try: _,data,before=st.load(self.root,app.config)
            except (ValueError,OSError,TypeError):
                forms.append(f'<p>{e(name)}: source list unavailable; check source settings.</p>');continue
            if not data['sources']: continue
            choices='<option value="">Choose a source</option><option value="*">All sources</option>'+''.join(f'<option value="{e(x["id"])}">{e(x["name"])} ({e(x.get("channel_id"))})</option>' for x in data['sources'])
            dest='<option value="">Choose destination</option>'+''.join(f'<option value="{e(n)}">{e(n)}</option>' for n in others)
            forms.append(f'<details><summary>Transfer from {e(name)}</summary><form id="cf-transfer-{e(name)}" method="post"><input type="hidden" name="token" value="{self.token}"><input type="hidden" name="action" value="source_transfer"><input type="hidden" name="profile" value="{e(name)}"><input type="hidden" name="snapshot" value="{st.digest(before)}"><label>Source<select name="source_id" required>{choices}</select></label><label>Destination<select name="destination" required>{dest}</select></label><label>Operation<select name="mode"><option value="copy">Copy (keep original)</option><option value="move">Move (disable original)</option></select></label><label><input type="checkbox" name="confirm" value="yes" required> Confirm transfer of the selected sources. Destination imports start disabled and unauthorized.</label><button>Transfer sources</button></form></details>')
        return '<section id="cf-source-transfer"><h2>Source management · copy / move</h2><p>Stop both profiles first. Move disables the original source, preserving its history. Existing clips and jobs are not transferred. Destination imports must be authorized and enabled. Destination editing defaults apply.</p>'+(''.join(forms) or '<p>Add a second profile and configure at least one source to transfer.</p>')+'</section>'

    def lifecycle(self,action,name,raw):
        configs=cl.configurations(self.root)
        if name not in configs: raise ValueError('Unknown profile')
        path=configs[name]; c=cl.read_config(path)
        check_isolation(configs)
        if action=='archive':
            if raw.get('confirm')!='yes' or name not in self.apps: raise ValueError('Confirm archive of an active profile')
            app=self.apps[name]; gate=self.request_gates[name]
            if not gate.acquire(blocking=False): raise ValueError('Profile dashboard is busy; try again after its action finishes')
            try:
                with app.control_lock:
                    app._cleanup_exited()
                    if app.child or getattr(app,'oauth_running',False) or self.schedule_snapshots[name].busy:
                        raise ValueError('Stop this profile and wait for its connection/schedule checks to finish')
                    if app.original!=path.read_bytes(): raise ValueError('Profile changed; restart Master before archiving')
                    with cl.idle_guard(self.root,c):
                        recovered=cl.recover_abandoned(self.root,c)
                        cl.check_idle(self.root,c)
                        cl.archive(path)
                        app.retired=True
                        self.desired.discard(name); self.restart_after.pop(name,None); self.restart_delay.pop(name,None)
                server=self.servers.pop(name); server.shutdown(); server.server_close()
                self.apps.pop(name); self.schedule_snapshots.pop(name); self.request_gates.pop(name)
            finally: gate.release()
            return 'Archived '+name+'. Automation is stopped; all local data and remote schedules retained.'+ (f' Recovered {len(recovered)} abandoned processing job(s).' if recovered else '')
        if name in self.apps: raise ValueError('Archive the profile first')
        if action=='restore':
            if raw.get('confirm')!='yes': raise ValueError('Confirm restore')
            with cl.idle_guard(self.root,c): cl.restore(path)
            try: self.refresh()
            except Exception:
                if name not in self.apps: cl.archive(path.with_name('config.yaml'))
                raise
            return 'Restored '+name+'. Profile is stopped and uploads are paused; verify connection before resuming.'
        if raw.get('delete_name')!=name or raw.get('confirm')!='yes': raise ValueError('Type the exact profile name and confirm permanent local deletion')
        if path.name not in cl.CONFIG_NAMES[1:]: raise ValueError('Archive before deletion')
        with cl.idle_guard(self.root,c):
            trees=cl.owned_trees(self.root,name,c,configs)
            cl.purge(self.root,name,path,c,trees)
        cl.remove_empty_trees(trees,cl.lock_paths(self.root,c))
        return 'Deleted local profile '+name+'. Remote YouTube videos and schedules unchanged.'
    def status(self):
        from pipeline.instagram_publisher import ig_connection_summary
        with self.lock: return {name:dict(worker_status(app),oauth=connection_status(app),instagram=ig_connection_summary(app.config,root=self.root),details=details(app),youtube_schedule=self.schedule_snapshots[name].poll(app),privacy_notice=pc.notice_status(app.config)) for name,app in self.apps.items()}
    def page(self):
        e=lambda x:html.escape(str(x),quote=True)
        def form(action,name,label,confirm=False):
            return f'<form method="post"><input type="hidden" name="token" value="{self.token}"><input type="hidden" name="action" value="{action}"><input type="hidden" name="profile" value="{e(name)}">'+('<label><input type="checkbox" name="confirm" value="yes"> I reviewed real footage &amp; remote schedules</label>' if confirm else '')+f'<button>{label}</button></form>'
        def lifecycle_form(action,name,label,delete=False):
            return f'<form method="post" class="cf-lifecycle-form"><input type="hidden" name="token" value="{self.token}"><input type="hidden" name="action" value="{action}"><input type="hidden" name="profile" value="{e(name)}">'+(f'<label>Type profile name ({e(name)})<input name="delete_name" required autocomplete="off"></label>' if delete else '')+'<label><input type="checkbox" name="confirm" value="yes" required> '+('Permanently erase this profile’s local files, unpublished clips, credentials and duplicate history. Re-adding the destination will require checking past uploads.' if delete else 'Confirm '+action)+'</label><button>'+label+'</button></form>'
        cards=[]
        from pipeline.instagram_publisher import ig_connection_summary
        with self.lock:
            for name,app in self.apps.items():
                p=self.servers[name].server_port; url=f'http://127.0.0.1:{p}'; live=worker_status(app); opts=app.config.get('editing_v12',{})
                identity=connection_status(app); ig_info=ig_connection_summary(app.config,root=self.root)
                counts=''.join(f'<span>{e(k.replace("_"," "))}: <strong>{e(v)}</strong></span>' for k,v in live['counts'].items()) or 'No clips'
                cards.append(f'<section data-profile="{e(name)}"><div class="cf-channel-heading"><h2 class="cf-channel-name">{e(identity["title"])}</h2><div class="cf-heading-actions"><button type="button" class="cf-details-toggle" aria-expanded="false" aria-controls="details-{e(name)}">Details</button><a class="cf-edit-link" href="{url}/automation-setup#destination">Edit settings</a></div></div><p class="cf-oauth" data-state="{e(identity["state"])}">{e(identity["message"])}</p><p class="cf-oauth cf-ig-status" data-state="{e("verified" if ig_info["state"]=="connected" else ig_info["state"])}">Instagram: {e(ig_info["message"])} · <a href="{url}/automation-setup#instagram">Setup / Connect IG Reels</a></p><p>{e(name)} · {e(opts.get("niche","mixed"))}</p><span class="cf-live" data-state="{e(live["state"])}">{e(live["state"].upper())}</span> <span class="cf-upload">{"Uploads PAUSED" if opts.get("pause_uploads",True) else "Upload gate OPEN"}</span><p class="cf-sub cf-heartbeat">Heartbeat: {e(live["heartbeat_seconds"])} seconds</p><p class="cf-sub cf-services">{e(live["recorded"])}</p><div class="cf-yt-schedule" aria-label="YouTube scheduled videos"><div class="cf-yt-label">Scheduled on YouTube</div><div class="cf-yt-number">—</div><p class="cf-yt-note cf-sub">Checking saved channel…</p><p class="cf-yt-next cf-sub"></p><details><summary>Next scheduled videos</summary><div class="cf-yt-list"></div></details>'+form('refresh_schedules',name,'Refresh YouTube count')+f'</div><div class="cf-metrics">{counts}</div><details class="cf-channel-details" id="details-{e(name)}"><summary>Channel details</summary><dl class="cf-detail-list"></dl><div class="cf-detail-actions"><a href="{url}/automation-setup#destination">Edit channel</a><a href="{url}/automation-setup#instagram">Edit Instagram</a><a href="{url}/automation-setup#sources">Edit sources</a><a href="{url}/automation-setup#storage">Edit storage &amp; schedule</a><a href="{url}/automation-setup#music">Edit music</a></div><small>Profile media excludes other profiles’ Creator Studio assets. Shared storage guard and disk availability apply across channels.</small></details><p class="cf-sub cf-active">Loading job status…</p><p class="cf-sub cf-processing"></p><div class="cf-flow" role="status"><div class="cf-flow-title">Checking pipeline flow…</div><div class="cf-flow-list"></div></div><details class="cf-cal-wrap"><summary>Publishing calendar · profile timezone</summary><p class="cf-sub cf-schedule"></p><div class="cf-cal"></div><small>Local recorded schedules, not a live YouTube visibility check.</small></details><p class="cf-sub cf-errors"></p><p><a href="{url}/">Dashboard &amp; review</a> · <a href="{url}/automation-setup">OAuth, sources &amp; schedules</a> · <a href="{url}/automation-setup#instagram">Instagram Reels</a> · <a href="{url}/studio">Creator Studio</a></p>'+form('check_oauth',name,'Check saved connection')+form('start',name,'Start')+form('stop',name,'Stop')+form('pause',name,'Pause uploads')+form('resume',name,'Resume eligible uploads',True)+'<details><summary>Channel lifecycle</summary><p>Stop the profile before archiving. Archiving preserves all files and remote schedules.</p>'+lifecycle_form('archive',name,'Archive profile')+'</details>'+pc.panel(name,self.token,app.config)+'</section>')
            for name,path in cl.configurations(self.root).items():
                if path.name=='config.yaml': continue
                deleting=path.name=='config.deleting.yaml'
                label='Deletion interrupted' if deleting else 'Archived'
                controls='' if deleting else lifecycle_form('restore',name,'Restore profile')
                if name!='default': controls+=lifecycle_form('delete',name,'Retry permanent deletion' if deleting else 'Delete local profile',True)
                else: controls+='<p>The original default profile uses shared paths; only archiving is supported.</p>'
                cards.append(f'<section data-profile="{e(name)}" data-lifecycle="{e(label)}"><h2>{e(name)}</h2><p><strong>{label}</strong> · Not running</p><p>Local files still count toward shared storage until removed. Existing YouTube videos and schedules are untouched.</p>'+controls+'</section>')
        from pipeline.release_guard import restricted
        private_source_choice='' if restricted() or restricted(self.root) else '<label><input type="checkbox" name="private_sources" value="yes"> Enable authorized YouTube-source monitoring (private development only; I have content rights and applicable platform permission).</label>'
        return '''<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>ClipForge Master</title><style>body{font:16px system-ui;background:#0c1321;color:#edf3ff;max-width:1000px;margin:30px auto;padding:0 20px}section{background:#17253b;border:1px solid #344762;border-radius:14px;padding:20px;margin:16px 0}a{color:#82dfff}button,input,select{font:inherit;padding:7px;border-radius:7px;border:1px solid #506381;background:#20324f;color:white}form{display:inline-block;margin:4px}label{display:block}small{color:#afbed5}</style><style>'''+CSS+'''</style><body><header class="cf-hero"><div class="eyebrow">CLIPFORGE / STUDIO</div><h1>ClipForge AI · Master control</h1><p>Independent channel profiles, one shared processing lock. No credentials displayed. Stop a profile before editing general settings. Upload gates can be changed live; in-flight uploads may finish.</p></header><p id="live-status" role="status" class="cf-sub">Live status connecting…</p><script src="/master-status.js" defer></script><script src="/dashboard-actions.js" defer></script>'''+f'<p id="cf-action-result" role="status">{e(self.message)}</p>'+'<div class="cf-tools">'+form('start_all','','Start enabled channels')+form('stop_all','','Stop all')+'</div><div class="cf-master-grid">'+''.join(cards)+'</div>'+self.transfer_panel(e)+f'<section><h2>Add an independent channel</h2><form class="cf-create-profile" method="post"><input type="hidden" name="token" value="{self.token}"><input type="hidden" name="action" value="create"><label>Profile name<input name="profile" placeholder="e.g. ClipPod LRD" maxlength="64" required></label><small>Use a unique name. Capital letters become lowercase and spaces become hyphens. The name default is reserved.</small><label>YouTube UC channel ID<input name="channel" required></label><label>Niche<select name="niche"><option>podcast</option><option>gaming</option><option>mixed</option></select></label>{private_source_choice}<button>Create profile</button></form></section><small>Loopback only. Stopping locally does not cancel remote YouTube schedules. Upload resumes never bypass legacy/quality or duplicate checks.</small></body></html>'
    def close(self):
        self.shutdown_event.set()
        if hasattr(self,'supervisor'): self.supervisor.join(timeout=10)
        self.desired.clear()
        for server in self.servers.values(): server.shutdown(); server.server_close()
        for app in self.apps.values(): app.stop()


def serve(root,port=8772,autostart=False):
    root=Path(root).resolve()
    with ApplicationLock(root/'data'/'master.lock'):
        master=None; server=None
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def good(self): return self.headers.get_all('Host')==[f'127.0.0.1:{port}'] and self.path in ('/','/api/master-status','/master-status.js','/dashboard-actions.js','/login','/logout')
            def redirect(self, path, cookie=None):
                self.send_response(303); self.send_header('Location',path); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length','0')
                if cookie: self.send_header('Set-Cookie',cookie)
                self.end_headers()
            def reply(self,status,body,kind="text/html; charset=utf-8"):
                b=body.encode(); self.send_response(status); self.send_header('Content-Type',kind); self.send_header('Content-Length',str(len(b))); self.send_header('Cache-Control','no-store'); self.send_header('X-Frame-Options','DENY'); self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"); self.end_headers(); self.wfile.write(b)
            def do_GET(self):
                if not self.good(): return self.reply(403,'Forbidden')
                auth=master.workspace_auth
                if auth is not None:
                    if self.path=='/login':
                        return self.redirect('/') if auth.authenticated(self.headers) else self.reply(200,auth.page())
                    if not auth.authenticated(self.headers):
                        return self.redirect('/login') if self.path in ('/','/logout') else self.reply(401,'Sign in to the workspace first')
                    if self.path=='/logout': return self.reply(200,auth.page(logout=True))
                elif self.path in ('/login','/logout'): return self.reply(404,'Not found')
                try:
                    if self.path=="/api/master-status": return self.reply(200,json.dumps(master.status()),"application/json; charset=utf-8")
                    if self.path=="/dashboard-actions.js": return self.reply(200,ACTION_JS,"application/javascript; charset=utf-8")
                    if self.path=="/master-status.js": return self.reply(200,MASTER_JS,"application/javascript; charset=utf-8")
                    from pipeline.ui_theme import master_page
                    page=master_page(master.page())
                    if auth is not None: page=page.replace("<body>", "<body>"+auth.banner(),1)
                    self.reply(200,page)
                except Exception: self.reply(500,'Master status unavailable; check terminal.')
            def do_POST(self):
                if not self.good(): return self.reply(403,'Forbidden')
                auth=master.workspace_auth
                if self.path in ('/login','/logout'):
                    if auth is None: return self.reply(404,'Not found')
                    try: form=auth.read_form(self,port)
                    except (ValueError,UnicodeError,OverflowError): return self.reply(403,'Invalid login or logout request')
                    if self.path=='/login':
                        raw=auth.login(form.get('password',''))
                        if raw is None: return self.reply(401,auth.page(error='Sign in failed. Check your password or retry after the cooldown.'))
                        return self.redirect('/',auth.cookie_header(raw))
                    if not auth.authenticated(self.headers): return self.reply(401,'Sign in first')
                    auth.logout(self.headers); return self.redirect('/login',auth.cookie_header())
                if self.path!='/': return self.reply(403,'Forbidden')
                if auth is not None and not auth.authenticated(self.headers): return self.reply(401,'Sign in to the workspace first')
                if self.headers.get('Origin') not in (None,f'http://127.0.0.1:{port}'): return self.reply(403,'Origin rejected')
                submitted_action=None
                try:
                    size=int(self.headers.get('Content-Length',0))
                    if not 0<size<=8192: return self.reply(400,'Invalid length')
                    raw={k:v[0] for k,v in parse_qs(self.rfile.read(size).decode(),max_num_fields=12).items()}
                    if not hmac.compare_digest(raw.pop('token',''),master.token): return self.reply(403,'Invalid token')
                    submitted_action=raw.get('action')
                    message=master.action(raw); ok=True
                except (ValueError,RuntimeError,OSError,AssertionError) as exc:
                    message='Action refused: '+str(exc)[:250]; ok=False
                except Exception as exc:
                    logging.getLogger(__name__).warning('Master action failed: %s',type(exc).__name__)
                    message='Action failed; check local logs.'; ok=False
                master.message=message
                if self.headers.get('X-ClipForge-Action')=='1':
                    self.reply(200 if ok else 400,json.dumps({'ok':ok,'message':message}),"application/json; charset=utf-8")
                else:
                    self.send_response(303); self.send_header('Location','/'); self.end_headers()
                if ok and submitted_action=='shutdown_master':
                    def _stop_master():
                        time.sleep(0.15)
                        server.shutdown()
                    threading.Thread(target=_stop_master,daemon=True,name='clipforge-master-shutdown').start()
        try:
            server=ThreadingHTTPServer(('127.0.0.1',port),Handler); master=Master(root,port)
            if autostart and master.workspace_auth is not None:
                raise ValueError('Managed workspaces start automation explicitly after sign-in')
            if autostart: print(master.action({'action':'start_all'}),flush=True)
            print(f'ClipForge master: http://127.0.0.1:{port}/',flush=True)
            # Linux and Windows container shutdown follows the same safe path as Ctrl+C.
            from pipeline.process_containment import install_shutdown_handlers
            install_shutdown_handlers(raise_keyboard_interrupt=True)
            server.serve_forever()
        except KeyboardInterrupt: pass
        finally:
            if server: server.server_close()
            if master: master.close()
