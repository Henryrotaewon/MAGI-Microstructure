"""Non-scored isolated funding arithmetic and fail-closed evidence check.
No order, funds, settlement-mark inference, or official position admission.
The synthetic ledger is deliberately separate from any round ledger.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal as D
from preflight import require,dec
from readiness_v2 import canonical
from hashlib import sha256
from pathlib import Path
import json,sys
import dot_gate_public_probe as gate

FUNDING_DOC="https://miniapp.gate.com/help/futures/futures-logic/27569/funding-rate-and-funding-fee"
VALUE_DOC="https://www.gate.com/help/futures/futures/22147/position-value-calculation/position-value-calculation"

def rate_evidence(record):
    require(record["kind"]=="funding" and record["status"]==200 and not record["error"],"realized rate unavailable")
    rows=json.loads(gate.verify(record))
    require(len(rows)==1,"expected one explicit funding event")
    row=rows[0]; t=int(row["t"])
    require(t>0 and datetime.fromisoformat(record["received"])>=datetime.fromtimestamp(t,timezone.utc),"future settlement")
    return dict(settled_s=t,rate=str(dec(row["r"])),raw_sha256=record["raw_sha256"])

def check_public(record):
    """A public realized rate alone cannot price the funding payment."""
    return dict(status="BLOCKED_EXACT_SETTLEMENT_MARK_AND_SCOPE",score_eligible=False,
                venue_admitted=False,realized_rate=rate_evidence(record),settlement_mark=None,
                funding_payment=None,source=FUNDING_DOC,value_source=VALUE_DOC)

@dataclass(frozen=True)
class SyntheticIsolatedFunding:
    contracts:int
    multiplier:D
    side:int
    opened_s:int
    period_s:int
    first_settlement_s:int
    margin:D
    def replay(self,events):
        require(type(self.contracts) is int and self.contracts>0 and self.side in (-1,1),"bad contract position")
        require(self.opened_s<self.first_settlement_s and self.period_s>0,"bad settlement schedule")
        qty=dec(self.multiplier,positive=True)*self.contracts
        margin=dec(self.margin,positive=True);rows=[];head="0"*64
        for i,event in enumerate(events):
            t=self.first_settlement_s+i*self.period_s
            require(event["kind"]=="SYNTHETIC_EXACT_MARK" and event["settled_s"]==t and event["mark_s"]==t,
                    "missing, duplicate, out-of-order, or non-exact settlement mark")
            require(margin>0,"position no longer funded; liquidation settlement not implemented")
            mark=dec(event["mark"],positive=True);rate=dec(event["rate"])
            require(abs(rate)<=1,"bad rate")
            amount=-self.side*qty*mark*rate
            updated=margin+amount
            # Do not clip to zero or manufacture a liquidation fill.
            require(updated>0,"funding exhausts margin; liquidation pending")
            body=dict(seq=i+1,previous=head,settled_s=t,side=self.side,quantity=qty,mark=mark,
                      rate=rate,funding=amount,margin_before=margin,margin_after=updated,
                      synthetic=True,score_eligible=False)
            head=sha256(canonical(body).encode()).hexdigest()
            rows.append(dict(body=body,hash=head));margin=updated
        return dict(status="SYNTHETIC_ONLY",venue_admitted=False,score_eligible=False,head=head,rows=rows,margin=margin)

if __name__=="__main__":
    record=json.loads(Path(sys.argv[1]).read_text())
    print(canonical(check_public(record)))
