"""Public GitHub workflow read only; never dispatch or alter actions."""
from datetime import datetime,timezone
import urllib.request,json
from concurrent.futures import ThreadPoolExecutor
ROOT='https://api.github.com/repos/Henryrotaewon/MAGI-Microstructure'
def get(url):
 with urllib.request.urlopen(url,timeout=10) as f:return json.load(f)
def check(name):
 try:
  w=get(ROOT+'/actions/workflows/'+name);r=get(ROOT+'/actions/workflows/'+str(w['id'])+'/runs?per_page=50');runs=[{k:x[k] for k in ('id','event','status','conclusion','created_at','head_sha','html_url')} for x in r['workflow_runs']]
  return name,dict(id=w['id'],state=w['state'],total_count=r['total_count'],runs=runs,scheduled_count=sum(x['event']=='schedule' for x in runs))
 except Exception as e:return name,dict(error=str(e))
names=['perplexity-main-round.yml','perplexity-main-round-2.yml','perplexity-main-round-3.yml','perplexity-main-round-relay-test.yml']
with ThreadPoolExecutor(4) as pool:result=dict(pool.map(check,names))
print(json.dumps(dict(checked_at=datetime.now(timezone.utc).isoformat(),workflows=result),indent=2))
