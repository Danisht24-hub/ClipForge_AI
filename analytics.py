import argparse
import json
import time
from pathlib import Path
import yaml
from pipeline.analytics import PerformanceAnalytics


def main():
    p=argparse.ArgumentParser(description='Read-only publishing performance snapshots')
    p.add_argument('--config',default='config.yaml'); modes=p.add_mutually_exclusive_group(required=True)
    for option in ('--stats','--fetch','--continuous'): modes.add_argument(option,action='store_true')
    a=p.parse_args(); config=yaml.safe_load(Path(a.config).read_text(encoding='utf-8')); settings=config.get('analytics',{})
    service=PerformanceAnalytics(config)
    if a.stats: print(json.dumps(service.report(),indent=2)); return
    if a.fetch: print(json.dumps(service.fetch(),indent=2)); return
    if settings.get('enabled') is not True: raise SystemExit('Analytics polling disabled')
    interval=settings.get('poll_interval_seconds',3600)
    if type(interval) is not int or interval<300: raise ValueError('Analytics polling interval must be at least 300 seconds')
    try:
        while True:
            try: print(json.dumps(service.fetch()),flush=True)
            except Exception as e: print('Analytics polling failed:',type(e).__name__,flush=True)
            time.sleep(interval)
    except KeyboardInterrupt: return

if __name__=='__main__': main()
