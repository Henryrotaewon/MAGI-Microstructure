"""Independent PAPER checkpoint publisher. Separate state-only Git branch.
No force push, no score, fail closed on diverging or unverified remote head.
Local tests use disposable bare Git only; no trading services.
"""
import hashlib,json,os,re,shutil,subprocess,tempfile
from pathlib import Path
from preflight import Blocked,require
from readiness_v2 import canonical
from dot_integrated_shadow import atomic,read
from dot_spot_runtime import CapturedSpot
from durable_spot import timestamp
from readiness_v2 import RoundWindow

BRANCH_PREFIX="aurora-paper-runtime-state-"
INCLUDE_DIRS=("raw","strategy_candles","strategy_intents","exit_intents")
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def allowed(p):
    if p.is_symlink():return False
    if p.name=="window.json":return True
    if p.name.startswith("aurora-candidate-r") and p.suffix==".jsonl":return True
    return any(x in p.parts for x in INCLUDE_DIRS) and p.suffix in (".json",".jsonl")
def run(cwd,*args,timeout=30,check=True):
    c=subprocess.run(["git","-C",str(cwd),*args],capture_output=True,text=True,timeout=timeout)
    if check:require(c.returncode==0,"git "+args[0]+" failed: "+c.stderr.strip()[-250:])
    return c
def githead(cwd):
    c=run(cwd,"rev-parse","HEAD",check=False);return c.stdout.strip() if c.returncode==0 else None
def remotehead(cwd,branch):
    c=run(cwd,"ls-remote","--exit-code","--heads","origin","refs/heads/"+branch,check=False)
    if c.returncode==2:return None
    require(c.returncode==0,"remote state cannot be verified")
    rows=c.stdout.splitlines();require(len(rows)==1,"ambiguous remote state branch")
    h,r=rows[0].split();require(r=="refs/heads/"+branch and re.fullmatch("[0-9a-f]{40}",h),"unexpected remote head")
    return h

class Publisher:
    def __init__(self,checkout,branch,state_parent,runner):
        self.co=Path(checkout);self.branch=branch;self.parent=Path(state_parent);self.r=runner
        require(branch.startswith(BRANCH_PREFIX) and re.fullmatch("[a-zA-Z0-9-]+",branch),"separate Aurora state branch required")
        require(run(self.co,"branch","--show-current").stdout.strip()==branch,"wrong checkout branch")
        self.remote=remotehead(self.co,branch);self.local=githead(self.co)
        require(self.local==self.remote,"handoff has unuploaded or diverged state; reconcile before trade")
        require(not run(self.co,"status","--porcelain").stdout.strip(),"dirty checkout at handoff")
    def verify_remote(self):
        r=remotehead(self.co,self.branch);l=githead(self.co)
        require(r==l,"remote state unverified; no new risk")
        self.remote=r;self.local=l;return r
    def publish_pending(self):
        # A previous push may have succeeded but its acknowledgement been lost.
        l=githead(self.co);r=remotehead(self.co,self.branch)
        require(r in (self.remote,l),"unexpected remote change; no force push")
        if l!=r:
            require(l is not None,"missing local checkpoint")
            run(self.co,"push","origin","HEAD:refs/heads/"+self.branch,timeout=40)
        return self.verify_remote()
    def capture(self,target):
        """Copy stable economic journal and immutable raw/intent evidence under writer lease."""
        target=Path(target);target.mkdir()
        with self.r._locked():
            _,_,_,_,rows=self.r._rebuild()
            h=rows[-1]["hash"]
            files={}
            for p in self.parent.rglob("*"):
                if not p.is_file() or not allowed(p.relative_to(self.parent)):continue
                rel=p.relative_to(self.parent)
                # symlink guard is against source path, not relative name.
                require(not p.is_symlink(),"unexpected state symlink")
                q=target/rel;q.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,q);files[str(rel)]=sha(q)
            require("window.json" in files and any(k.endswith(".jsonl") for k in files),"checkpoint incomplete")
        return dict(schema=1,paper_only=True,score_eligible=False,journal_head=h,files=files)
    def checkpoint(self):
        self.publish_pending()
        # Never overwrite the checkout's local uncommitted state on recovery.
        require(not run(self.co,"status","--porcelain").stdout.strip(),"dirty checkpoint; preserve and reconcile")
        with tempfile.TemporaryDirectory() as d:
            temp=Path(d)/"checkpoint";manifest=self.capture(temp)
            old=self.co/"checkpoint_manifest.json"
            if old.exists() and read(old)==manifest:return dict(commit=self.verify_remote(),journal_head=manifest["journal_head"],changed=False)
            target=self.co/"checkpoint"
            if target.exists():shutil.rmtree(target)
            shutil.copytree(temp,target)
            atomic(old,manifest)
        run(self.co,"add","--","checkpoint","checkpoint_manifest.json")
        run(self.co,"commit","-m","[skip ci] Aurora PAPER checkpoint "+manifest["journal_head"][:12])
        self.local=githead(self.co)
        return dict(commit=self.publish_pending(),journal_head=manifest["journal_head"],changed=True)

def restore(checkout,branch,destination,gate=None):
    """Read-back verified remote Git, file hashes, and independent economic replay."""
    checkout=Path(checkout);dest=Path(destination)
    require(branch.startswith(BRANCH_PREFIX) and run(checkout,"branch","--show-current").stdout.strip()==branch,"wrong checkpoint branch")
    require(remotehead(checkout,branch)==githead(checkout) and not run(checkout,"status","--porcelain").stdout.strip(),"remote checkout stale/dirty")
    require(not dest.exists(),"destination must be fresh")
    m=read(checkout/"checkpoint_manifest.json");require(m["schema"]==1 and m["paper_only"] and not m["score_eligible"],"wrong checkpoint")
    src=checkout/"checkpoint"
    actual={str(p.relative_to(src)):sha(p) for p in src.rglob("*") if p.is_file() and not p.is_symlink()}
    require(actual==m["files"],"checkpoint file mismatch")
    shutil.copytree(src,dest)
    w=read(dest/"window.json");window=RoundWindow(w["number"],timestamp(w["starts"]),timestamp(w["ends"]),w["approval_ref"])
    r=CapturedSpot(dest/(f"aurora-paper-r{window.number}" if gate else f"aurora-shadow-r{window.number}"),window,gate=gate);r.replay(m["journal_head"])
    return m
