"""Read-only GitHub public workflow metadata; no dispatch, no write."""
import urllib.request,json
from datetime import datetime,timezone
ROOT='https://api.github.com/repos/Henryrotaewon/VPD-Investment'
def get(url):
 with urllib.request.urlopen(url,timeout=10) as f:return json.load(f)
try:
 w=get(ROOT+'/actions/workflows/claude-round2.yml')
 r=get(ROOT+'/actions/workflows/'+str(w['id'])+'/runs?per_page=100')
 print(json.dumps({'checked_at':datetime.now(timezone.utc).isoformat(),'workflow':{k:w[k] for k in ('id','name','path','state','html_url')},'total_count':r['total_count'],'runs':[{k:x[k] for k in ('id','event','status','conclusion','created_at','head_sha','html_url')} for x in r['workflow_runs']],'scheduled_runs':sum(x['event']=='schedule' for x in r['workflow_runs'])},ensure_ascii=False,indent=2))
except Exception as exc: print(json.dumps({'checked_at':datetime.now(timezone.utc).isoformat(),'error':str(exc)}))
