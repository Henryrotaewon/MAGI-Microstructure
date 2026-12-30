"""Independent pinned relay test: controlled clock and mocked git; no dispatch or remote writes."""
import sys,types
sys.modules['strategy']=types.ModuleType('strategy')
from target import main_round_relay as r
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace as S
from unittest.mock import patch
KST=timezone(timedelta(hours=9)); start=datetime(2027,1,3,9,tzinfo=KST)
class Clock:
 def __init__(self,t):self.t=t.timestamp()
 def now(self,tz):return datetime.fromtimestamp(self.t,tz)
 def time(self):return self.t
 def sleep(self,n):self.t+=n
def run(at,minutes,maxcycles=None,fail=None,dry=True,n=1):
 c=Clock(at);calls=[];commits=[];sync=[]
 def cycle(w):
  calls.append(c.now(KST).isoformat())
  if fail==len(calls):raise ValueError('fixture')
  return {'ok':True}
 with patch.object(r,'datetime',c),patch.object(r,'time',c),patch.object(r,'log'),patch.object(r,'commit_and_push_state',side_effect=lambda *a,**k:commits.append(k['commit_label']) or True),patch.object(r,'sync_state_branch',side_effect=lambda w,b:sync.append(b)):
  res=r.run_relay_loop(workdir=Path('.'),round_number=n,branch=r.DEFAULT_BRANCHES[n],ledger_filename=r._state_filename_for_round(n),minutes=minutes,interval_seconds=900,max_cycles=maxcycles,dry_run_git=dry,cycle_fn=cycle,sleep_fn=c.sleep)
 print('CYCLE',res,calls,commits,sync)
run(start-timedelta(minutes=30),10)
run(start-timedelta(minutes=1),35,3,2,False)
run(start+timedelta(days=7,hours=3),60)
for i in (2,3):run(start+timedelta(days=(i-1)*8),0,1,n=i)
def commit_test():
 calls=[];dirty=True
 def sh(cmd,wd):
  nonlocal dirty
  calls.append(cmd)
  if cmd[1]=='status':return S(returncode=0,stdout=' M ledger' if dirty else '',stderr='')
  if cmd[1]=='commit':dirty=False
  return S(returncode=1 if cmd[1]=='push' else 0,stdout='',stderr='network outage')
 with patch.object(Path,'exists',return_value=True),patch.object(r,'sh',side_effect=sh):
  a=r.commit_and_push_state(Path('.'),'r','ledger',commit_label='audit');count=len(calls);b=r.commit_and_push_state(Path('.'),'r','ledger',commit_label='safety')
 print('PUSH',a,b,'first',calls[:count],'retry_after_clean',calls[count:])
commit_test()
def sync_test():
 calls=[]
 def sh(cmd,wd):
  calls.append(cmd);return S(returncode=1 if cmd[1]=='fetch' else 0,stdout='',stderr='outage')
 c=Clock(start)
 with patch.object(r,'datetime',c),patch.object(r,'time',c),patch.object(r,'sh',side_effect=sh),patch.object(r,'commit_and_push_state',return_value=False),patch.object(r,'log'):
  res=r.run_relay_loop(workdir=Path('.'),round_number=1,branch='r',ledger_filename='ledger',minutes=1,interval_seconds=900,max_cycles=1,cycle_fn=lambda w:calls.append('TRADE'),sleep_fn=c.sleep)
 print('SYNC',res,calls)
sync_test()
