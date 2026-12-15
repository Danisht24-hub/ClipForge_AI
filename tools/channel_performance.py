"""Display raw YouTube counters per profile; no derived metrics or API calls."""
import json
import sys
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from pipeline.master_dashboard import profile_configs,check_isolation
from pipeline.analytics import PerformanceAnalytics


def main():
    configs=profile_configs(ROOT);check_isolation(configs)
    report={}
    for name,path in configs.items():
        c=yaml.safe_load(path.read_text(encoding='utf-8-sig'))
        report[name]=[{k:r.get(k) for k in ('queue_id','title','views','likes','comments','observed_at','privacy')}
                      for r in PerformanceAnalytics(c).report()]
    print(json.dumps(report,indent=2))
    print('Raw snapshots only; no calculated YouTube metrics or cross-profile aggregation.')

if __name__=='__main__':main()
