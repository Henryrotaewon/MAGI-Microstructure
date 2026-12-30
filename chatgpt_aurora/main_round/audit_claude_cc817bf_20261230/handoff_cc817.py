"""Independent two-worker / remote-rejection fixture. No external write or trading."""
import os, sys, tempfile, subprocess, json, shutil
from pathlib import Path
from handoff import Handoff
os.environ.update(GIT_AUTHOR_NAME="Independent",GIT_AUTHOR_EMAIL="audit@example.invalid", GIT_COMMITTER_NAME="Independent",GIT_COMMITTER_EMAIL="audit@example.invalid")
def sh(*args,cwd=None):
    return subprocess.run(args,cwd=cwd,check=True,capture_output=True,text=True).stdout.strip()
with tempfile.TemporaryDirectory() as tmp:
    p=Path(tmp); bare=p/'remote.git'; sh('git','init','--bare',str(bare))
    api={}
    def worker(label):
        d=p/('worker-'+label); sh('git','init','-b','ledger',str(d)); sh('git','remote','add','origin',str(bare),cwd=d)
        return Handoff(d,'ledger',label+'/1','fixture/repo',lambda path,raw=False:api.get(path),lambda _:None)
    a=worker('1'); assert a.open(0)==0
    f=a.d/'round1/ledger.jsonl';f.parent.mkdir();f.write_text('genesis\n'); a.commit('initial'); a.push()
    hook=bare/'hooks/pre-receive';hook.write_text('#!/bin/sh\nwhile read a b c; do [ "$c" = refs/heads/ledger ] && exit 1; done\nexit 0\n');hook.chmod(0o755)
    f.write_text('genesis\nfill-1\nfill-2\n');(f.parent/'state.json').write_text('{"n":3}')
    assert a.close(1)==1; assert a.keep(p/'artifact')
    b=worker('2'); assert b.open(0)==3
    assert sh('git','--git-dir',str(bare),'show','ledger:round1/ledger.jsonl')=='genesis'
    hook.unlink(); c=worker('3'); assert c.open(0)==0 and c.same()
    assert sh('git','--git-dir',str(bare),'show','ledger:round1/ledger.jsonl')=='genesis\nfill-1\nfill-2'
    assert json.loads((c.d/'round1/state.json').read_text())=={'n':3}
    print(json.dumps({'test':'push refused, successor blocked, recovery before resume','pass':True,'remote_rows_before':1,'remote_rows_after':3}))
    # Real missing worker: no surviving artifact. The bot intentionally resumes from last remote.
    (c.d/'round1/ledger.jsonl').write_text('genesis\nfill-1\nfill-2\nunsent-fill\n')
    api['repos/fixture/repo/actions/runs/3/attempts/1']={'status':'completed'}
    api['repos/fixture/repo/actions/runs/3/attempts/1/jobs']={'jobs':[{'steps':[{'name':'Keep ledger','conclusion':'cancelled'},{'name':'Upload unsent ledger','conclusion':'skipped'}]}]}
    d=worker('4');assert d.open(0)==0
    assert 'unsent-fill' not in (d.d/'round1/ledger.jsonl').read_text()
    note=json.loads((d.d/'handoff.jsonl').read_text().splitlines()[-1])['note']
    print(json.dumps({'test':'worker vanished with local-only fill','continuity':False,'resumes':True,'note':note},ensure_ascii=False))
