"""Read public workflow job metadata only."""
from datetime import datetime,timezone
import urllib.request,json
ROOT='https://api.github.com/repos/Henryrotaewon/MAGI-Microstructure'
out={}
for run in (52723874967,52723988893):
 try:
  with urllib.request.urlopen(ROOT+f'/actions/runs/{run}/jobs?per_page=30',timeout=10) as f:r=json.load(f)
  out[str(run)]=[{k:x[k] for k in ('id','name','status','conclusion','started_at','completed_at','html_url')}|{'steps':[{k:s[k] for k in ('name','status','conclusion')} for s in x['steps']]} for x in r['jobs']]
 except Exception as e:out[str(run)]={'error':str(e)}
print(json.dumps(dict(checked_at=datetime.now(timezone.utc).isoformat(),jobs=out),indent=2))
