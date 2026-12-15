"""No Google requests. Real platform storage plus simulated encrypted envelope tests."""
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from pipeline import token_store as ts
from pipeline.channel_connection import token_binding


def main():
    obj={'client_id':'fixture-client','refresh_token':'fixture-refresh-never-real','token':'fixture-access'}
    with tempfile.TemporaryDirectory() as d:
        root=Path(d).resolve(); p=root/'token.json';p.write_text(json.dumps(obj))
        app=SimpleNamespace(root=root,config={'youtube':{'token_path':'token.json'}})
        binding=token_binding(app);assert binding
        if ts.windows():
            assert ts.migrate_token(p)
            assert ts.encrypted(p) and ts.read_token(p)==obj
            assert b'fixture-refresh' not in p.read_bytes()
            assert not ts.migrate_token(p)
            print('PASS: native Windows DPAPI roundtrip and migration')
        else:
            ts.save_token(p,obj);assert ts.read_token(p)==obj and p.stat().st_mode & 0o777==0o600
            print('PASS: POSIX owner-only token save; native DPAPI skipped')
        assert token_binding(app)==binding
        # Simulated DPAPI only tests integration, not encryption strength.
        codec=lambda data,decrypt=False: bytes(x^0xA5 for x in data)
        with patch.object(ts,'windows',return_value=True),patch.object(ts,'_dpapi',side_effect=codec):
            p.write_text(json.dumps(obj));assert ts.migrate_token(p);assert ts.encrypted(p)
            assert ts.read_token(p)==obj and token_binding(app)==binding
            ts.save_token(p,dict(obj,token='changed-access'));assert token_binding(app)==binding
            before=p.read_bytes()
            with patch.object(ts,'_dpapi',side_effect=ts.TokenStorageError('fixture')):
                try:ts.save_token(p,obj)
                except ts.TokenStorageError:pass
                else:raise AssertionError('Storage failure not reported')
                assert p.read_bytes()==before
                assert token_binding(app) is None
            assert not list(root.glob('.oauth-*.tmp'))
        with patch.object(ts,'windows',return_value=False):
            try:ts.save_token(p,obj)
            except ts.TokenStorageError:pass
            else:raise AssertionError('Encrypted downgrade allowed')
        link=root/'alias.json'
        try:os.link(p,link)
        except OSError:print('SKIP: hardlink unavailable')
        else:
            try:ts.save_token(p,obj)
            except ts.TokenStorageError:pass
            else:raise AssertionError('Shared token write permitted')
            link.unlink()
        print('PASS: migration, stable identity binding, failed write preserves prior token, downgrade and hardlink protection')

if __name__=='__main__':main()
