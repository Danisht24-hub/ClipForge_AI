"""Task Scheduler entry point; no shell subprocess or credential arguments."""
import argparse
import os
import sys
from pathlib import Path
import yaml


def main():
    p=argparse.ArgumentParser(); p.add_argument('--config',required=True); a=p.parse_args()
    root=Path(__file__).resolve().parent; os.chdir(root)
    config=Path(a.config).resolve(); settings=yaml.safe_load(config.read_text(encoding='utf-8'))
    if settings.get('orchestrator',{}).get('enabled') is not True:
        raise SystemExit('Orchestrator disabled; no work started.')
    log=Path(settings['orchestrator'].get('log_directory','logs/orchestrator'))/'background.log'
    log.parent.mkdir(parents=True,exist_ok=True)
    with log.open('a',encoding='utf-8',buffering=1) as stream:
        sys.stdout=stream; sys.stderr=stream
        try:
            from pipeline.orchestrator import ClipForgeOrchestrator
            ClipForgeOrchestrator(config).run_continuous()
        finally:
            sys.stdout=sys.__stdout__; sys.stderr=sys.__stderr__

if __name__=='__main__': main()
