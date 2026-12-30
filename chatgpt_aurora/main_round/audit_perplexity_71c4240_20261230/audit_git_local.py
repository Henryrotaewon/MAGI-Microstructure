"""Local-only actual git operations against disposable bare repository. No GitHub mutation."""
import sys,types,subprocess,tempfile,json
from pathlib import Path
sys.modules['strategy']=types.ModuleType('strategy')
from target import main_round_relay as r
def git(p,*a,check=True):
 return subprocess.run(['git','-C',str(p),*a],capture_output=True,text=True,check=check)
with tempfile.TemporaryDirectory(prefix='aurora-p83-localgit-') as tmp:
 base=Path(tmp);remote=base/'bare.git';work=base/'worker';successor=base/'successor'
 remote.mkdir();git(remote,'init','--bare');work.mkdir();git(work,'init','-b','audit')
 git(work,'config','user.name','audit');git(work,'config','user.email','audit@example.invalid');git(work,'remote','add','origin',str(remote))
 ledger=work/'ledger.json';ledger.write_text('{"events": ["old"]}\n')
 git(work,'add','ledger.json');git(work,'commit','-m','old');git(work,'push','-u','origin','audit')
 initial_remote=git(remote,'rev-parse','audit').stdout.strip()
 ledger.write_text('{"events": ["old", "new-fill"]}\n')
 hook=remote/'hooks'/'pre-receive';hook.write_text('#!/bin/sh\necho simulated remote outage >&2\nexit 1\n');hook.chmod(0o755)
 first=r.commit_and_push_state(work,'audit','ledger.json',commit_label='audit fault')
 hook.unlink()
 safety=r.commit_and_push_state(work,'audit','ledger.json',commit_label='safety after recovery')
 local_head=git(work,'rev-parse','HEAD').stdout.strip()
 after=git(remote,'rev-parse','audit').stdout.strip()
 git(base,'clone','-b','audit',str(remote),str(successor))
 print(json.dumps(dict(initial_remote=initial_remote,local_head=local_head,after_safety_remote=after,first_push_return=first,safety_return=safety,local_ledger=json.loads(ledger.read_text()),successor_ledger=json.loads((successor/'ledger.json').read_text()),loss_on_fresh_worker=local_head!=after),indent=2))
