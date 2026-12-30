"""Host 2026-12-30 15:39 KST product admission, fees, transfers.
New products are not activated merely by a fee schedule. Old official fixtures
and historical ledger identities are deliberately unchanged. Pure PAPER gate,
no authenticated market/withdrawal/order calls.
"""
from dataclasses import dataclass
from datetime import datetime,timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlparse
import json,fcntl,os
from preflight import D,EXTRA,KST,Fee,dec,require
from readiness_v2 import aware,canonical,RoundWindow,RULES_URL,CIRCULATION_URL
from durable_spot import timestamp
from host_round_policy import HOST_TRANSFER_DURATION,check_transfer_policy

POLICY="henry-2026-12-30-1539-product-admission"
OVERSEAS={"binance","okx","gate"}
PARTICIPANTS={"CHATGPT-AURORA","즈니","Claude","Jene","Perplexity MAGI"}
SELF="CHATGPT-AURORA"
COMMON_CHECKS=frozenset(("official_market_terms","market_order_book","inventory_and_fill_replay",
    "fee_asset_and_cost","valuation_fx","settlement_and_ledger_replay","capital_route_or_prefund"))
DERIVATIVE_CHECKS=frozenset(("contract_unit_and_tier","funding_or_not_applicable_proof",
    "margin_liquidation_or_not_applicable_proof"))
# The term "spot" refers to ordinary spot, not margin, leveraged tokens or options.
@dataclass(frozen=True)
class Product:
    venue:str
    symbol:str
    kind:str
    quote:str
    def __post_init__(self):
        for x in (self.venue,self.symbol,self.kind,self.quote):
            require(isinstance(x,str) and x and x==x.strip(),"explicit product identity required")
    @property
    def key(self):return (self.venue,self.symbol,self.kind,self.quote)
    def json(self):return dict(venue=self.venue,symbol=self.symbol,kind=self.kind,quote=self.quote)

def base_fee(product):
    v,k,q=product.venue,product.kind,product.quote
    if (v,k,q)==("upbit","spot","KRW"):return D(".0005")
    if (v,k,q)==("bithumb","spot","KRW"):return D(".0025")
    if v in OVERSEAS and k=="spot":return D(".001")
    if v in OVERSEAS and k=="linear_perpetual" and q=="USDT":return D(".0005")
    return None

def https_url(value):
    require(isinstance(value,str),"source URL required")
    u=urlparse(value);require(u.scheme=="https" and u.netloc and not u.username and not u.password,"official HTTPS reference required")
    return value

def official_rate(product,evidence,at):
    """Caller establishes source authenticity and exact product applicability
    outside this pure calculator. Metadata attests that review; no guess from
    a deprecated API fee field or promotion is accepted."""
    require(evidence.get("product")==product.json(),"fee evidence product mismatch")
    require(evidence.get("basis")=="undiscounted_regular_market_taker","not ordinary undiscounted taker fee")
    require(evidence.get("official") is True,"official fee proof missing")
    https_url(evidence.get("url"))
    require(aware(timestamp(evidence["checked_at"]))<=aware(at),"future fee source")
    rate=dec(evidence["rate"]);require(0<=rate<1,"invalid official fee")
    floor=base_fee(product)
    return rate if floor is None else max(floor,rate)

def approved_cost(product,fee_evidence,notional,at):
    rate=official_rate(product,fee_evidence,at);n=dec(notional,positive=True)
    return dict(product=product.json(),standard_rate=rate,standard_taker=n*rate,host_extra=n*EXTRA,
                total=n*(rate+EXTRA),policy=POLICY,score_eligible=False)

def next_day_0900(at):
    t=aware(at);return (t+timedelta(days=1)).replace(hour=9,minute=0,second=0,microsecond=0)

def initial_cutoff(window):
    return (aware(window.starts)-timedelta(days=1)).replace(hour=18,minute=0,second=0,microsecond=0)

def validate_admission(record,window,*,policy=POLICY,rate_resolver=official_rate,base_resolver=base_fee):
    """Validated, published record is a necessary gate, not a running engine
    or permission to trade real money. Fee cross-check only for off-table
    products. Runtime evidence is mandatory for all products."""
    p=Product(**record["product"]);owner=record["participant"]
    require(owner==SELF,"own participant records only")
    require(record["policy"]==policy and record["round"]==window.number,"wrong rule/round")
    verified=timestamp(record["verified_at"]);reported=timestamp(record["reported_at"])
    require(verified<=reported<window.ends,"verification must precede timely publication")
    report=record["circular_report"]
    https_url(report);require(urlparse(report).hostname in ("app.notion.com","notion.so","www.notion.so"),"circular receipt required")
    fee=record["fee"];rate=rate_resolver(p,fee,verified)
    cross=record.get("crosscheck")
    if base_resolver(p) is None:
        require(isinstance(cross,dict) and cross.get("participant") in PARTICIPANTS-{owner},"independent participant fee confirmation required")
        require(cross.get("fee_url")==fee["url"] and dec(cross.get("rate"))==dec(fee["rate"]),"crosscheck not same fee")
        require(timestamp(fee["checked_at"])<=timestamp(cross["checked_at"])<=reported,"crosscheck time mismatch")
        https_url(cross.get("receipt"))
    checks=record["checks"]
    needed=COMMON_CHECKS|(DERIVATIVE_CHECKS if p.kind!="spot" else frozenset())
    require(needed<=set(checks),"missing runtime verification")
    require(all(isinstance(checks[x],str) and checks[x].strip() for x in needed),"verification reference missing")
    fingerprint=record["calculation_sha256"]
    require(isinstance(fingerprint,str) and len(fingerprint)==64 and all(c in "0123456789abcdef" for c in fingerprint),"immutable calculation fingerprint required")
    active=window.starts if reported<=initial_cutoff(window) else max(window.starts,next_day_0900(reported))
    # A report on the last day may be eligible only in the next round; do not allow late round activation.
    require(active<window.ends,"activation falls outside this round")
    return dict(activation=active,standard_rate=rate,fee_source=fee["url"],calculation_sha256=fingerprint,
                product=p.json(),policy=policy,score_eligible=False)

class ProductAdmissionJournal:
    """Append-only single-round registry; externally anchor the head at publish.
    This calculation does not validate the contents of a linked evidence file:
    the caller must independently verify links/results before registering a row.
    No official active records are created by the candidate code."""
    def __init__(self,path,window,*,validator=validate_admission):
        self.path=Path(path);self.window=window;self.validator=validator
        require(self.path.name==f"aurora-product-admission-r{window.number}.jsonl","isolated registry file required")
        self.lock=self.path.with_suffix(".lock")
    def _read(self,expected_head=None):
        rows=[];head=None;seen=set()
        if self.path.exists():
            for line in self.path.read_text().splitlines(keepends=True):
                require(line.endswith("\n"),"torn admission row")
                r=json.loads(line);body=r["body"]
                require(body["seq"]==len(rows)+1 and body["previous"]==head,"admission chain broken")
                require(sha256(canonical(body).encode()).hexdigest()==r["hash"],"admission hash mismatch")
                require(json.loads(canonical(self.validator(body["record"],self.window)))==body["result"],"admission calculation discrepancy")
                key=Product(**body["record"]["product"]).key
                require(key not in seen,"existing product calculation immutable")
                require(not rows or timestamp(body["record"]["reported_at"])>=timestamp(rows[-1]["body"]["record"]["reported_at"]),"reversed publication time")
                seen.add(key);rows.append(r);head=r["hash"]
        if expected_head is not None:require(head==expected_head,"external admission anchor mismatch")
        return rows,head,seen
    def append(self,record,*,expected_head=None):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.lock.open("a") as f:
            fcntl.flock(f,fcntl.LOCK_EX)
            rows,head,seen=self._read(expected_head)
            require(not rows or expected_head is not None,"existing registry requires external anchor")
            p=Product(**record["product"])
            require(p.key not in seen,"existing calculation may not be replaced")
            require(not rows or timestamp(record["reported_at"])>=timestamp(rows[-1]["body"]["record"]["reported_at"]),"reversed publication time")
            body=dict(seq=len(rows)+1,previous=head,record=record,result=self.validator(record,self.window))
            row=dict(body=body,hash=sha256(canonical(body).encode()).hexdigest())
            with self.path.open("a") as out:out.write(canonical(row)+"\n");out.flush();os.fsync(out.fileno())
            return row
    def eligible(self,product,at,*,expected_head):
        require(expected_head is not None,"external admission anchor required")
        rows,_,_=self._read(expected_head)
        for row in rows:
            x=row["body"]
            if x["record"]["product"]==product.json():
                require(self.window.starts<=aware(at)<self.window.ends and timestamp(x["result"]["activation"])<=aware(at),"before effective time or outside round")
                return x["result"]
        require(False,"product not verified and published")

def withdrawal_params(*,src,dest,asset,network,qty,at,evidence):
    """New evidence requires explicit official asset/network fee (fixed and
    variable, including explicit zero), connected route and minima. Recheck
    published fee/status before use. No fallback to previous receipt or guess.
    Historical 15-minute logic is retained and verified below."""
    at=aware(at);qty=dec(qty,positive=True)
    require(src!=dest and bool(network),"invalid route")
    require(all(evidence.get(k)==v for k,v in dict(src=src,dest=dest,asset=asset,network=network).items()),"route evidence mismatch")
    fee=evidence.get("official_withdrawal_fee")
    require(isinstance(fee,dict) and fee.get("official") is True,"official coin/network withdrawal fee missing")
    require(fee.get("asset")==asset and fee.get("network")==network and fee.get("venue")==src,"fee coin/network mismatch")
    https_url(fee.get("url"))
    require(timestamp(fee["checked_at"])<=at,"future fee evidence")
    require("fixed" in fee and "rate" in fee,"no inferred fee components")
    fixed,rate=dec(fee["fixed"]),dec(fee["rate"])
    require(fixed>=0 and 0<=rate<1,"bad withdrawal charge")
    total=fixed+qty*rate
    require(qty>total,"fee consumes transfer")
    require(qty>=dec(evidence["minimum_withdrawal"],positive=True) and qty-total>=dec(evidence["minimum_deposit"],positive=True),"route minimum not met")
    ev=dict(evidence,fee_asset=asset,fee_qty=total,fee_ref=fee["url"])
    params=dict(src=src,dest=dest,asset=asset,network=network,fee=total,enabled=True,evidence=ev,arrival=at+HOST_TRANSFER_DURATION)
    check_transfer_policy(json.loads(canonical(params)),at)
    return dict(params,qty=qty,net_qty=qty-total,score_eligible=False,policy=POLICY)

def received_asset_deltas(product,fee_evidence,side,qty,gross,at,*,fee_asset_source):
    """Candidate USDT spot arithmetic when exchange explicitly says standard
    fee is deducted from the asset received (Binance/OKX official guides).
    Additional host cost is separately denominated in quote currency, no
    duplicate debit and never a gross base-credit on a buy.
    Actual order quantity/lot/min/dust/market rules are separate gates."""
    require(product.kind=="spot" and product.venue in OVERSEAS and product.quote=="USDT","candidate USDT spot only")
    require(fee_asset_source in ("https://www.binance.com/en-IN/support/faq/detail/e85d6e703b874674840122196b89780a",
                                  "https://www.okx.com/fees"),"received-asset fee source not verified")
    require((product.venue=="binance" and "binance.com" in fee_asset_source) or
            (product.venue=="okx" and "okx.com" in fee_asset_source),"fee asset source venue mismatch")
    qty,gross=dec(qty,positive=True),dec(gross,positive=True)
    rate=official_rate(product,fee_evidence,at);extra=gross*EXTRA
    require(side in ("buy","sell"),"side")
    if side=="buy":
        return dict(base_delta=qty*(1-rate),quote_delta=-gross-extra,standard_fee_asset=product.symbol.split("/")[0],
                    standard_fee_qty=qty*rate,standard_fee_quote_equiv=gross*rate,extra_quote=extra,score_eligible=False)
    return dict(base_delta=-qty,quote_delta=gross*(1-rate)-extra,standard_fee_asset=product.quote,
                standard_fee_qty=gross*rate,standard_fee_quote_equiv=gross*rate,extra_quote=extra,score_eligible=False)
