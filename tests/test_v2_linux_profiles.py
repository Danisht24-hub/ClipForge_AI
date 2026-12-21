"""Offline profile-name, re-creation and Linux launcher regression tests."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
from pipeline.channel_profiles import create_profile, normalize_name, check_slot
from pipeline import channel_lifecycle as cl
from pipeline import token_store as ts
from clipforge_desktop import run_console

CID='UC'+'a'*22
OTHER='UC'+'b'*22

class ProfileTests(unittest.TestCase):
    def test_normalized_names_and_reserved(self):
        self.assertEqual(normalize_name(' ClipPod LRD '),'clippod-lrd')
        self.assertEqual(normalize_name('ClipRush'),'cliprush')
        for bad in ('default','DEFAULT','CON','lpt1','../podcast','foo/bar','a'*33,'1pod','é',''):
            with self.subTest(bad=bad), self.assertRaises(ValueError):normalize_name(bad)
    def test_duplicate_active_archive_and_interrupted(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); p=create_profile(root,'ClipPod LRD',CID,{})
            self.assertEqual(p.parent.name,'clippod-lrd')
            with self.assertRaisesRegex(ValueError,'active'):create_profile(root,'CLIPPOD LRD',OTHER,{})
            with self.assertRaisesRegex(ValueError,'already configured'):create_profile(root,'another',CID,{})
            archived=cl.archive(p)
            with self.assertRaisesRegex(ValueError,'archived'):create_profile(root,'another',CID,{})
            deleting=archived.with_name('config.deleting.yaml');archived.rename(deleting)
            with self.assertRaisesRegex(ValueError,'interrupted deletion'):create_profile(root,'ClipPod LRD',OTHER,{})
            self.assertTrue(deleting.is_file())
    def test_real_purge_and_readd(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); p=create_profile(root,'Podcast',CID,{})
            cfg=cl.read_config(p); media=p.parent/'raw'/'fixture.mp4';media.parent.mkdir();media.write_bytes(b'fixture')
            token=Path(cfg['youtube']['token_path']);token.parent.mkdir(parents=True);token.write_bytes(b'fixture')
            db=Path(cfg['publishing']['database_path']);db.parent.mkdir()
            with closing(sqlite3.connect(db)) as con:
                con.execute('CREATE TABLE publishing_queue(status TEXT)');con.execute("INSERT INTO publishing_queue VALUES ('uploaded')");con.commit()
            a=cl.archive(p);trees=cl.owned_trees(root,'podcast',cfg,cl.configurations(root))
            with patch('pipeline.application_lock.resource_path',return_value=root/'test_render.lock'):
                with cl.idle_guard(root,cfg):cl.purge(root,'podcast',a,cfg,trees)
            cl.remove_empty_trees(trees,cl.lock_paths(root,cfg))
            self.assertFalse(media.exists());self.assertFalse(token.exists());self.assertFalse(db.exists());self.assertEqual(cl.configurations(root),{})
            # Simulate harmless empty directories left by a failed Windows rmdir.
            (p.parent/'database').mkdir(parents=True,exist_ok=True)
            token.parent.mkdir(parents=True,exist_ok=True)
            p2=create_profile(root,' PODCAST ',CID,{},require_consent=True)
            self.assertEqual(p2,p);new=cl.read_config(p2)
            self.assertTrue(new['editing_v12']['pause_uploads']);self.assertFalse(new['publishing']['auto_upload']);self.assertTrue(new['privacy_consent_required']);self.assertFalse(token.exists())
    def test_leftover_files_block_without_modification(self):
        for rel in ('data/profiles/podcast/database/publishing_queue.db','credentials/profiles/podcast/token.json','data/creator_jobs/podcast/x/state.json','data/creator_assets/podcast/x.mp4','data/channel_identity/podcast.json'):
            with tempfile.TemporaryDirectory() as td:
                root=Path(td); old=root/rel;old.parent.mkdir(parents=True);old.write_bytes(b'keep')
                with self.assertRaisesRegex(ValueError,'Leftover'):create_profile(root,'Podcast',CID,{})
                self.assertEqual(old.read_bytes(),b'keep');self.assertFalse((root/'data/profiles/podcast/config.yaml').exists())
    def test_empty_slot_read_only_and_case_collision(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.assertEqual(check_slot(root,'Podcast'),'podcast');self.assertEqual(list(root.iterdir()),[])
            (root/'data/profiles/Podcast').mkdir(parents=True)
            with self.assertRaisesRegex(ValueError,'spelling'):create_profile(root,'podcast',CID,{})
    @unittest.skipIf(os.name=='nt','symlink privileges may be unavailable on Windows')
    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);external=root/'external';external.mkdir();(external/'keep').write_text('keep');p=root/'data/profiles';p.mkdir(parents=True);(p/'podcast').symlink_to(external,target_is_directory=True)
            with self.assertRaises(ValueError):create_profile(root,'podcast',CID,{})
            self.assertEqual((external/'keep').read_text(),'keep')

class LinuxTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='posix','Linux/POSIX permission and terminal checks')
    def test_terminal_argv(self):
        with patch('clipforge_desktop.sys.platform','linux'),patch('clipforge_desktop.shutil.which',side_effect=lambda n:'/usr/bin/gnome-terminal' if n=='gnome-terminal' else None),patch('clipforge_desktop.subprocess.Popen') as pop:
            run_console(['/some path/python','script.py','--parent','a; b'])
            self.assertEqual(pop.call_args.args[0],['/usr/bin/gnome-terminal','--','/some path/python','script.py','--parent','a; b'])
            self.assertTrue(pop.call_args.kwargs['start_new_session'])
        with patch('clipforge_desktop.sys.platform','linux'),patch('clipforge_desktop.shutil.which',side_effect=lambda n:'/usr/bin/ptyxis' if n=='ptyxis' else None),patch('clipforge_desktop.subprocess.Popen') as pop:
            run_console(['/some path/python','script.py'])
            self.assertEqual(pop.call_args.args[0],['/usr/bin/ptyxis','--','/some path/python','script.py'])
            self.assertTrue(pop.call_args.kwargs['start_new_session'])
        with patch('clipforge_desktop.sys.platform','linux'),patch('clipforge_desktop.shutil.which',return_value=None):
            with self.assertRaisesRegex(RuntimeError,'terminal'):run_console(['python'])
    @unittest.skipIf(os.name=='nt','symlink privileges may be unavailable on Windows')
    def test_workspace_inside_symlink_containment(self):
        from pipeline import workspace_auth as wa
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);ws=base/'ws';actual=ws/'actual';prof=ws/'data/profiles/podcast'
            actual.mkdir(parents=True);prof.mkdir(parents=True)
            (ws/'link').symlink_to(actual,target_is_directory=True)
            ext_link=base/'ext_link'
            ext_link.symlink_to(ws,target_is_directory=True)
            with self.assertRaises(ValueError):wa.inside(ws,'link/token.json')
            with self.assertRaises(ValueError):wa.inside(ws,ws/'link/token.json')
            with self.assertRaises(ValueError):wa.inside(ws,ext_link/'data/profiles/podcast/config.yaml')
    @unittest.skipUnless(os.name=='posix','POSIX file modes')
    def test_linux_token_and_windows_token_refusal(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'token.json';ts.save_token(p,{'token':'fixture'});self.assertEqual(p.stat().st_mode&0o777,0o600)
            self.assertEqual(ts.read_token(p),{'token':'fixture'})
            p.write_bytes(ts.MAGIC+b'fixture')
            with self.assertRaises(ts.TokenStorageError):ts.read_token(p)
            with self.assertRaises(ts.TokenStorageError):ts.save_token(p,{'token':'new'})
            self.assertEqual(p.read_bytes(),ts.MAGIC+b'fixture')

if __name__=='__main__':unittest.main(verbosity=2)
