"""Candidate-only remote relay. Isolated branch and verified state; no official writes.

The underlying Git operations use fast-forward only, with preserved pending
local commits if a push is refused or its acknowledgement is lost. The caller
must keep the writer isolated and stop entry on unverified remote state.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil,json,re
from preflight import require
from dot_remote_checkpoint import run,githead,remotehead
from dot_portfolio_checkpoint import pack,restore
from dot_portfolio_spot_bridge import PortfolioSpotStrategy
from dot_portfolio_migration import PortfolioMigration
from readiness_v2 import canonical

def state_branch(window,branch=None):
    base=f"aurora-portfolio-shadow-state-r{window.number}"
    branch=branch or base
    require(branch==base or bool(re.fullmatch(re.escape(base)+r"-rehearsal-[0-9]+",branch)),
            "not a candidate-only state branch")
    return branch

class Relay:
    def __init__(self,checkout,runner,branch=None):
        self.co=Path(checkout);self.r=runner
        require(isinstance(runner,PortfolioMigration),"candidate only")
        self.branch=state_branch(runner.window,branch)
        self._check_branch()
        self.remote=remotehead(self.co,self.branch)
        require(self.remote==githead(self.co),"remote handoff not reconciled")
        self._clean()
        self._prefix()
    def _check_branch(self):
        require(run(self.co,"branch","--show-current").stdout.strip()==self.branch,"wrong candidate relay branch")
    def _clean(self):
        require(not run(self.co,"status","--porcelain").stdout.strip(),"dirty candidate relay checkout")
    def verify(self):
        self._check_branch()
        require(remotehead(self.co,self.branch)==githead(self.co),"candidate remote not verified")
        self._clean()
        return githead(self.co)
    def _prefix(self):
        src=self.co/"portfolio-checkpoint-shadow-state"
        require(src.is_dir(),"missing previous candidate checkpoint")
        m=json.loads((src/"manifest.json").read_text())
        # Restore the old state into a disposable candidate, not into live storage.
        with TemporaryDirectory() as d:
            dst=Path(d)/self.r.root.name
            old,_=restore(src,dst,self.r.window,m["journal_head"],fixture_mode=self.r.fixture_mode)
            PortfolioSpotStrategy(old).verify_intents(m["journal_head"])
            require(self.r.j.path.read_bytes().startswith(old.j.path.read_bytes()),"candidate economic journal diverged")
            for k,h in m["files"].items():
                # prior journal is a prefix; all other previously committed
                # evidence is immutable and must be present with same bytes.
                if k==old.j.path.name:continue
                require((self.r.root/k).is_file() and (self.r.root/k).read_bytes()==(dst/k).read_bytes(),
                    "prior published proof changed or missing")
    def publish(self,*,runtime=False):
        self._check_branch();local=githead(self.co);remote=remotehead(self.co,self.branch)
        require(remote in (local,self.remote),"remote changed independently")
        self._clean()
        if local!=remote: # resume prior local commit; old remote is exact
            run(self.co,"push","origin","HEAD:refs/heads/"+self.branch,timeout=40)
            self.remote=self.verify()
        else:self.remote=remote
        self._prefix()
        head=self.r.runtime_head() if runtime else self.r.replay()["head"]
        if not runtime:PortfolioSpotStrategy(self.r).verify_intents(head)
        with TemporaryDirectory() as d:
            p=Path(d)/"portfolio-checkpoint-shadow-state"
            m=pack(self.r,p,head,runtime=runtime)
            dest=self.co/p.name
            if json.loads((dest/"manifest.json").read_text())==m:return dict(commit=self.verify(),head=head,changed=False)
            shutil.rmtree(dest);shutil.copytree(p,dest)
        run(self.co,"add","--","portfolio-checkpoint-shadow-state")
        run(self.co,"commit","-m","[skip ci] candidate portfolio "+head[:12])
        run(self.co,"push","origin","HEAD:refs/heads/"+self.branch,timeout=40)
        self.remote=self.verify()
        return dict(commit=self.remote,head=head,changed=True)

    def publish_runtime(self):
        return self.publish(runtime=True)

def restore_head(checkout,dst,window,*,fixture_mode=False,branch=None):
    checkout=Path(checkout)
    branch=state_branch(window,branch)
    require(run(checkout,"branch","--show-current").stdout.strip()==branch,"wrong candidate relay branch")
    require(githead(checkout)==remotehead(checkout,branch),"candidate remote not verified")
    require(not run(checkout,"status","--porcelain").stdout.strip(),"dirty candidate checkout")
    cp=checkout/"portfolio-checkpoint-shadow-state"
    m=json.loads((cp/"manifest.json").read_text())
    r,result=restore(cp,dst,window,m["journal_head"],fixture_mode=fixture_mode)
    PortfolioSpotStrategy(r).verify_intents(m["journal_head"])
    return r,result
