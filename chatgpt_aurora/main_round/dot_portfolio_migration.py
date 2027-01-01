"""Read-only-prefix, append-only *non-scored* portfolio migration rehearsal.
Never operate an official path. Preserve byte-identical previous spot journal,
single capital, same existing spot processing; candidate derivative extension
is chained to exact old head and requires separate product admission.
"""
from pathlib import Path
import json,shutil
from hashlib import sha256
from preflight import PaperLedger,require
from durable_spot import state,normalize,timestamp
from readiness_v2 import CandidateJournal
from dot_spot_runtime import CapturedSpot
from dot_binance_shadow_journal import DerivativeShadow,KINDS
from dot_binance_derivative_ledger import IsolatedBTC
from dot_binance_funding_backfill import FundingTracker
from dot_public_capture import Archive

META="migration_anchor.json"
def copy_prefix(src,dst,window,head):
    src,dst=Path(src),Path(dst)
    require(dst.name==f"aurora-portfolio-shadow-r{window.number}" and not dst.exists(),"fresh isolated portfolio shadow required")
    require(src.name in (f"aurora-paper-r{window.number}",f"aurora-shadow-r{window.number}"),"invalid source copy")
    # It is the caller's local validated snapshot, not a live runtime location.
    journal=src/f"aurora-candidate-r{window.number}.jsonl"
    require(journal.is_file() and (src/"raw").is_dir(),"missing old evidence")
    rows=CandidateJournal(journal,window).replay(expected_head=head)
    require(rows and rows[-1]["hash"]==head,"old head not authenticated")
    dst.mkdir();shutil.copy2(journal,dst/journal.name);shutil.copytree(src/"raw",dst/"raw")
    data=journal.read_bytes()
    (dst/META).write_text(json.dumps(dict(anchor=head,prefix_rows=len(rows),prefix_bytes=len(data),
        prefix_sha256=sha256(data).hexdigest(),score_eligible=False),sort_keys=True)+"\n")
    return head

class PortfolioMigration(DerivativeShadow):
    def __init__(self,root,window,*,fixture_mode=False):
        self.root=Path(root);self.window=window;self.fixture_mode=fixture_mode
        require(self.root.name==f"aurora-portfolio-shadow-r{window.number}","isolated migration root only")
        self.meta=json.loads((self.root/META).read_text());require(self.meta["score_eligible"] is False,"invalid migration manifest")
        self.archive=Archive(self.root/"raw")
        self.j=CandidateJournal(self.root/f"aurora-candidate-r{window.number}.jsonl",window)
    def _legacy(self):
        # Reuse the pinned original CapturedSpot logic without opening an
        # official path; do not reinterpret its events or call a trade API.
        runner=CapturedSpot.__new__(CapturedSpot)
        runner.window=self.window;runner.archive=self.archive;runner.gate=None
        return runner
    def _replay(self,expected=None):
        rows=self.j.replay(expected_head=expected);n=self.meta["prefix_rows"]
        raw=self.j.path.read_bytes()
        require(len(rows)>=n and sha256(raw[:self.meta["prefix_bytes"]]).hexdigest()==self.meta["prefix_sha256"] and rows[n-1]["hash"]==self.meta["anchor"],"original prefix altered")
        b=PaperLedger();e=IsolatedBTC(b,fixture_mode=self.fixture_mode);e.tracker=FundingTracker();legacy=self._legacy()
        ids={"genesis"};slots=set();oldpending={};pending={};final={}
        first=rows[0]["body"]
        require(timestamp(first["at"])==self.window.starts and first["kind"]=="snapshot" and first["payload"]==normalize(dict(command="genesis",id="genesis",state=state(b),score_eligible=False)),"legacy genesis mismatch")
        for row in rows[1:n]:
            body=row["body"];p=body["payload"];uid=p["id"];kind=p["command"];at=timestamp(body["at"])
            require(uid not in ids and {"fill":"trade","snapshot":"snapshot","missed_slot":"snapshot","fx_settle":"correction","fx_hold":"correction","valuation_fx_poll":"correction","valuation_fx_hold":"correction"}.get(kind)==body["kind"],"legacy command/id mismatch")
            out=legacy._process(b,slots,oldpending,uid,kind,p["inputs"],at)
            require(out==p["output"],"exact legacy economic replay discrepancy")
            ids.add(uid)
        require(not oldpending,"settle existing legacy FX before migration")
        for i,row in enumerate(rows[n:]):
            body=row["body"];p=body["payload"];uid=p["id"];at=timestamp(body["at"]);cmd=p["command"]
            require(uid not in ids and (i==0)==(cmd=="portfolio_attach"),"extension sequence/duplicate")
            if cmd=="portfolio_attach":
                require(body["kind"]=="strategy_change" and p["inputs"]=={"source_head":self.meta["anchor"],"mode":"PAPER_CANDIDATE_ONLY"},"invalid attach")
                out=self._state(b,e,pending,final)
            else:
                require(cmd.startswith("portfolio_") and KINDS[cmd.removeprefix("portfolio_")]==body["kind"],"invalid extension command")
                out=self._apply(b,e,pending,final,uid,cmd.removeprefix("portfolio_"),p["inputs"],at)
            require(normalize(out)==p["output"],"extension replay discrepancy");ids.add(uid)
        return b,e,pending,final,ids,rows
    def submit(self,uid,command,inputs,at,expected=None):
        p=normalize(inputs)
        with self.lease():
            b,e,pending,final,ids,rows=self._replay(expected)
            started=len(rows)>self.meta["prefix_rows"]
            require(uid not in ids and (not started)==(command=="portfolio_attach"),"invalid extension")
            if command=="portfolio_attach":
                require(p=={"source_head":self.meta["anchor"],"mode":"PAPER_CANDIDATE_ONLY"},"invalid source anchor")
                kind="strategy_change";out=self._state(b,e,pending,final)
            else:
                require(command in {"portfolio_"+x for x in KINDS if x!="genesis"},"unsupported extension")
                cmd=command.removeprefix("portfolio_");kind=KINDS[cmd];out=self._apply(b,e,pending,final,uid,cmd,p,at)
            out=normalize(out);h=self.j.append(at,kind,dict(id=uid,command=command,inputs=p,output=out,score_eligible=False))
            return out,h
