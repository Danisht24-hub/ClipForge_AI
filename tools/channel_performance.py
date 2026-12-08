"""Read existing analytics snapshots by profile and category; no API or policy mutation."""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from pipeline.master_dashboard import profile_configs,check_isolation
from pipeline.analytics import PerformanceAnalytics


def main():
    configs=profile_configs(ROOT);check_isolation(configs);report={}
    for name,path in configs.items():
        c=yaml.safe_load(path.read_text(encoding='utf-8-sig'));analytics=PerformanceAnalytics(c);groups=defaultdict(list); clips={q['id']:q for q in analytics.queue.get_clips() if q['channel_id']==name}
        for row in analytics.report():
            if row['queue_id'] in clips and row.get('views') is not None:groups[clips[row['queue_id']].get('category') or 'general'].append(row)
        report[name]=[{'category':category,'clips':len(rows),'median_views':statistics.median(r['views'] for r in rows),'median_view_delta':statistics.median([r['view_delta'] for r in rows if r.get('view_delta') is not None]) if any(r.get('view_delta') is not None for r in rows) else None} for category,rows in groups.items()]
    print(json.dumps(report,indent=2));print('Descriptive snapshots only; different video ages and small samples can bias comparisons. No automatic content strategy changes.')

if __name__=='__main__':main()
