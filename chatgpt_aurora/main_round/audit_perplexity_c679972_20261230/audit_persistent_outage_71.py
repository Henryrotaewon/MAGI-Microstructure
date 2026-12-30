"""Disposable real git test: final push fails until old worker disappears; ordinary scheduled fresh worker sees old state."""
import sys,types,subprocess,tempfile,json
from pathlib import Path
sys.modules['strategy']=types.ModuleType('strategy')
from target import main_round_relay as r
def git(p,*a):return subprocess.run(['git','-C',str(p),*a],capture_output=True,text=True,check=True)
with tempfile.TemporaryDirectory(prefix='aurora-p71-localgit-') as tmp:
 base=Path(tmp);remote=base/'bare.git';work=base/'worker';fresh=base/'fresh'
 remote.mkdir();git(remote,'init','--bare');work.mkdir();git(work,'init','-b','audit');git(work,'config','user.name','audit');git(work,'config','user.email','audit@example.invalid');git(work,'remote','add','origin',str(remote))
 p=work/'ledger.json';p.write_text('{"events":["old"]}\n');git(work,'add','ledger.json');git(work,'commit','-m','old');git(work,'push','-u','origin','audit');old=git(remote,'rev-parse','audit').stdout.strip()
 p.write_text('{"events":["old","new-fill"]}\n')
 hook=remote/'hooks'/'pre-receive';hook.write_text('#!/bin/sh\nexit 1\n');hook.chmod(0o755)
 failed=r.commit_and_push_state(work,'audit','ledger.json',commit_label='cycle')
 safety=r.commit_and_push_state(work,'audit','ledger.json',commit_label='safety')
 local_head=git(work,'rev-parse','HEAD').stdout.strip();hook.unlink()
 # Existing worker did not survive. New cron runner clones remotely visible state.
 git(base,'clone','-b','audit',str(remote),str(fresh));sync=r.sync_state_branch(fresh,'audit')
 print(json.dumps(dict(first_push=failed,safety_push=safety,old_worker_head=local_head,remote_head=old,new_worker_ledger=json.loads((fresh/'ledger.json').read_text()),sync=sync,stale_state_can_run=sync['ok'] and local_head!=old),indent=2))
