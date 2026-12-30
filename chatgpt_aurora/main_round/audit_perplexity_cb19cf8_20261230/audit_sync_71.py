"""Independent fixed relay failure/cadence rerun; mock Git and clock, no remote writes."""
import sys,types
sys.modules['strategy']=types.ModuleType('strategy')
from target import main_round_relay as r
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace as S
from unittest.mock import patch
KST=timezone(timedelta(hours=9));start=datetime(2027,1,3,9,tzinfo=KST)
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
 with patch.object(r,'datetime',c),patch.object(r,'time',c),patch.object(r,'log'),patch.object(r,'commit_and_push_state',side_effect=lambda *a,**k:commits.append(k['commit_label']) or True),patch.object(r,'sync_state_branch',side_effect=lambda w,b:(sync.append(b) or {'ok':True})):
  res=r.run_relay_loop(workdir=Path('.'),round_number=n,branch=r.DEFAULT_BRANCHES[n],ledger_filename=r._state_filename_for_round(n),minutes=minutes,interval_seconds=900,max_cycles=maxcycles,dry_run_git=dry,cycle_fn=cycle,sleep_fn=c.sleep)
 print('CYCLE',res,calls,commits,sync)
run(start-timedelta(minutes=30),10)
run(start-timedelta(minutes=1),35,3,2,False)
run(start+timedelta(days=7,hours=3),60)
for i in (2,3):run(start+timedelta(days=(i-1)*8),0,1,n=i)
def sync_case(which):
 calls=[]
 def sh(cmd,wd):
  calls.append(cmd);op=cmd[1];rc=0;s=''
  if op=='ls-remote':rc=128 if which=='ls' else 0;s='a'*40+' refs/heads/r' if rc==0 else ''
  if op=='fetch' and which=='fetch':rc=1
  if op=='rev-parse':s='a'*40 if which=='same_dirty' else 'b'*40
  if op=='status':s=' M ledger' if which in ('same_dirty','dirty') else ''
  if op=='pull' and which=='rebase':rc=1
  return S(returncode=rc,stdout=s,stderr='fixture')
 c=Clock(start)
 with patch.object(r,'datetime',c),patch.object(r,'time',c),patch.object(r,'sh',side_effect=sh),patch.object(r,'commit_and_push_state',return_value=False),patch.object(r,'log'):
  res=r.run_relay_loop(workdir=Path('.'),round_number=1,branch='r',ledger_filename='ledger',minutes=1,interval_seconds=900,max_cycles=1,cycle_fn=lambda w:calls.append('TRADE'),sleep_fn=c.sleep)
 print('SYNC',which,res,calls)
for case in ('ls','fetch','dirty','rebase','same_dirty'):sync_case(case)
