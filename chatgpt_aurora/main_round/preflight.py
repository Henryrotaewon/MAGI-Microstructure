"""Main-round candidate, offline paper calculator only.

No API keys, order routes, current arena state or production imports.
All fee/currency/contract inputs must be supplied; fixtures are not approval.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_DOWN
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

D = Decimal
ZERO = D("0")
EXTRA = D("0.0005")
PARTICIPATION = D("0.10")
KST = ZoneInfo("Asia/Seoul")
ROUNDS = tuple((datetime(2027, 1, day, 9, tzinfo=KST),
                datetime(2027, 1, day+7, 9, tzinfo=KST))
               for day in (3, 11, 19))
SEED_KRW = D("5000000")


class Blocked(ValueError):
    """Missing evidence, non-executable or unapproved input."""


def require(ok, msg):
    if not ok:
        raise Blocked(msg)


def dec(x, *, positive=False):
    require(not isinstance(x, (float, bool)), "use exact decimal inputs")
    try:
        value = D(x)
    except Exception as exc:
        raise Blocked("invalid decimal") from exc
    require(value.is_finite() and (not positive or value > 0), "invalid amount")
    return value


def age(now, then, max_seconds=5):
    require(isinstance(now, datetime) and isinstance(then, datetime)
            and now.utcoffset() is not None and then.utcoffset() is not None,
            "timestamps must be timezone-aware")
    require(timedelta(0) <= now-then <= timedelta(seconds=max_seconds), "stale/future evidence")


@dataclass(frozen=True)
class Fee:
    venue: str
    product: str
    rate: D
    version: str
    source: str
    approved: bool = False

    def validate(self, venue, product, fixture):
        require((self.venue, self.product) == (venue, product), "fee venue/product mismatch")
        require(0 <= dec(self.rate) < 1 and self.version and self.source, "fee evidence missing")
        require(self.approved or fixture, "common fee table not approved")


@dataclass(frozen=True)
class FX:
    venue: str
    rate: D
    trade_at: datetime
    received_at: datetime
    trade_id: str
    primary_failed: bool = False

    def validate(self, now):
        require(self.venue == "upbit" or (self.venue == "bithumb" and self.primary_failed),
                "FX fallback requires Upbit failure")
        require(bool(self.trade_id), "FX trade ID missing")
        age(now, self.trade_at)
        age(now, self.received_at)
        require(self.trade_at <= self.received_at, "FX trade after receipt")
        return dec(self.rate, positive=True)


@dataclass(frozen=True)
class Quote:
    venue: str
    symbol: str
    product: str
    update_id: str
    venue_at: datetime
    receipt: datetime
    bids: tuple
    asks: tuple

    def validate(self, now, signal):
        require(self.update_id and self.venue and self.symbol and self.product in ("spot","linear"),
                "quote identity missing")
        age(now, self.venue_at)
        age(now, self.receipt)
        require(isinstance(signal, datetime) and signal.utcoffset() is not None, "signal timezone required")
        require(self.venue_at <= self.receipt and signal < self.receipt, "quote must follow signal")
        for levels in (self.bids, self.asks):
            require(bool(levels) and all(dec(p, positive=True) and dec(q, positive=True)
                                          for p,q in levels), "invalid quote levels")
        bp, ap = [p for p,q in self.bids], [p for p,q in self.asks]
        require(bp == sorted(set(bp), reverse=True) and ap == sorted(set(ap))
                and bp[0] < ap[0], "invalid/crossed book")


class Depth:
    """Per venue/instrument snapshot budget; no consumption on failed fill."""
    def __init__(self):
        self.current = {}

    def plan(self, quote, side, qty, now, signal):
        quote.validate(now, signal)
        qty = dec(qty, positive=True)
        require(side in ("buy", "sell"), "invalid side")
        key = quote.venue, quote.symbol, quote.product
        prev = self.current.get(key)
        if prev:
            prior, used = prev
            if quote.update_id == prior.update_id:
                require((quote.venue_at,quote.bids,quote.asks) ==
                        (prior.venue_at,prior.bids,prior.asks), "snapshot ID reused with changed data")
                used = dict(used)
            else:
                require(quote.venue_at > prior.venue_at, "old/non-increasing snapshot")
                used = {}
        else:
            used = {}
        remaining, gross = qty, ZERO
        fills = []
        for price, shown in (quote.asks if side == "buy" else quote.bids):
            k = side, price
            take = min(remaining, max(ZERO, shown*PARTICIPATION-used.get(k,ZERO)))
            if take:
                used[k] = used.get(k,ZERO)+take
                fills.append((price,take))
                remaining -= take
                gross += price*take
            if remaining == 0:
                break
        require(remaining == 0, "insufficient unused depth")
        return key, (quote,used), gross, tuple(fills)

    def commit(self, plan):
        self.current[plan[0]] = plan[1]


def sync_pair(a,b,now,signal,*,strict_exchange_skew=False):
    a.validate(now,signal); b.validate(now,signal)
    require(a.venue != b.venue and a.symbol == b.symbol and a.product == b.product == "spot",
            "only matching spot contracts for this reference path")
    # Host final rule 2026-12-29: only receipt-time simultaneity is common.
    require(abs(a.receipt-b.receipt)<=timedelta(seconds=2),
            "paired quote skew" if strict_exchange_skew else "paired receipt skew")
    if strict_exchange_skew:
        require(abs(a.venue_at-b.venue_at)<=timedelta(seconds=2), "paired quote skew")


def encode(value):
    if isinstance(value, D): return str(value)
    if isinstance(value, datetime): return value.isoformat()
    raise TypeError(type(value).__name__)


def digest(s): return sha256(s.encode()).hexdigest()


class PaperLedger:
    """Single-currency-account fixture book. No external I/O."""
    def __init__(self, cash_krw=SEED_KRW, *, fixture=True):
        require(fixture, "candidate is not authorized for scored/real trading")
        self.fixture = fixture
        require(dec(cash_krw, positive=True)==SEED_KRW, "round must begin with 5M KRW")
        self.balances = {("upbit","KRW"): cash_krw}
        self.pending = {}
        self.depth = Depth()
        self._rows = []
        self._last_at = None

    @property
    def rows(self): return tuple(self._rows)

    def balance(self, venue, asset): return self.balances.get((venue,asset),ZERO)

    def _check_time(self, at):
        require(at.utcoffset() is not None, "timezone required")
        require(self._last_at is None or at>=self._last_at, "event time reversed")

    def _record(self, kind, at, **data):
        self._check_time(at)
        require(all(x>=0 for x in self.balances.values()), "negative balance")
        row = {"sequence":len(self._rows)+1, "previous_hash":digest(self._rows[-1]) if self._rows else None,
               "kind":kind,"at":at,"data":data,
               "balances_after":[[v,a,q] for (v,a),q in sorted(self.balances.items())],
               "locked_after":list(self.pending.values())}
        self._rows.append(json.dumps(row,default=encode,sort_keys=True,separators=(",",":")))
        self._last_at = at

    def spot(self, quote, side, qty, fee, at, signal, fx=None, *, reason="strategy"):
        self._check_time(at)
        qty=dec(qty,positive=True)
        require(quote.product=="spot", "spot execution only")
        base, currency = quote.symbol.split("/")
        require(currency in ("KRW","USDT"), "unsupported quote currency")
        rate = D("1") if currency=="KRW" else (fx.validate(at) if fx else None)
        require(rate is not None, "missing transaction FX")
        fee.validate(quote.venue,"spot",self.fixture)
        plan = self.depth.plan(quote,side,qty,at,signal)
        gross = plan[2]; costs = gross*(fee.rate+EXTRA)
        venue = quote.venue
        if side=="buy":
            require(self.balance(venue,currency)>=gross+costs, "cash insufficient")
            self.balances[venue,currency] = self.balance(venue,currency)-gross-costs
            self.balances[venue,base] = self.balance(venue,base)+qty
        else:
            require(self.balance(venue,base)>=qty, "inventory insufficient")
            self.balances[venue,base] = self.balance(venue,base)-qty
            self.balances[venue,currency] = self.balance(venue,currency)+gross-costs
        self.depth.commit(plan)
        self._record("spot_fill",at,venue=venue,symbol=quote.symbol,side=side,quantity=qty,
                     reason=reason,quote_id=quote.update_id,quote_at=quote.venue_at,received_at=quote.receipt,
                     signal_at=signal,levels=plan[3],gross=gross,taker_fee=gross*fee.rate,
                     extra_cost=gross*EXTRA,fee_version=fee.version,fee_source=fee.source,
                     fx_rate=rate,fx_evidence=vars(fx) if currency=="USDT" else None)
        return gross,costs

    def transfer(self, id, src, dest, asset, qty, fee, at, arrival, *, network, evidence, enabled):
        self._check_time(at)
        qty,fee=dec(qty,positive=True),dec(fee)
        require(enabled and network and evidence and src!=dest, "network unavailable/unverified")
        require(id and id not in self.pending and all(json.loads(x)["data"].get("id")!=id for x in self._rows),
                "duplicate transfer ID")
        require(arrival.utcoffset() is not None and arrival>at and 0<=fee<qty, "bad transfer details")
        require(self.balance(src,asset)>=qty,"insufficient transfer inventory")
        self.balances[src,asset]=self.balance(src,asset)-qty
        self.pending[id]=dict(id=id,src=src,dest=dest,asset=asset,amount=qty-fee,
                              fee=fee,network=network,evidence=evidence,departure=at,arrival=arrival)
        self._record("transfer_lock",at,**self.pending[id])

    def arrive(self,id,at,*,evidence):
        self._check_time(at)
        t=self.pending.get(id)
        require(t and at>=t["arrival"] and evidence, "transfer not confirmed arrived")
        key=t["dest"],t["asset"]
        self.balances[key]=self.balances.get(key,ZERO)+t["amount"]
        del self.pending[id]
        self._record("transfer_arrival",at,id=id,arrival_evidence=evidence,actual_duration_s=(at-t["departure"]).total_seconds())

    def inventory(self, asset):
        """Total quantity including in-flight exactly once (not spendable)."""
        return sum((q for (v,a),q in self.balances.items() if a==asset),ZERO)+sum(
            (t["amount"] for t in self.pending.values() if t["asset"]==asset),ZERO)


@dataclass(frozen=True)
class LinearTerms:
    trade_venue: str
    price_venue: str
    symbol: str
    unit: D
    lot: D
    min_contracts: D
    max_contracts: D
    max_leverage: D
    mmr: D
    checked_at: datetime
    evidence: str

    def quantity(self, requested, leverage, now, *, arbitrage=False):
        age(now,self.checked_at,600)
        require(self.evidence and (self.trade_venue==self.price_venue or
                (self.trade_venue=="binance" and not arbitrage)), "invalid derivative source")
        n=(dec(requested,positive=True)/dec(self.unit,positive=True)/dec(self.lot,positive=True)
           ).to_integral_value(rounding=ROUND_DOWN)*self.lot
        require(0<self.min_contracts<=n<=self.max_contracts,"contract size outside tier")
        require(1<=dec(leverage)<=self.max_leverage and 0<self.mmr<1
                and D(1)/leverage>self.mmr,"leverage/tier violation")
        return n*self.unit


def funding(side,qty,mark,realized_rate):
    require(side in (-1,1),"side")
    return -side*dec(qty,positive=True)*dec(mark,positive=True)*dec(realized_rate)


def liquidation_trigger(side,qty,entry,mark,margin,mmr,close_fee_rate,accrued_funding=ZERO):
    """Simple linear isolated fixture threshold, NOT exchange tier formula."""
    require(side in (-1,1),"side")
    qty,entry,mark,margin=(dec(x,positive=True) for x in (qty,entry,mark,margin))
    mmr,close_fee_rate=dec(mmr),dec(close_fee_rate)
    require(0<mmr<1 and 0<=close_fee_rate<1,"invalid maintenance terms")
    equity=margin+side*qty*(mark-entry)+dec(accrued_funding)
    return equity<=qty*mark*(mmr+close_fee_rate)


def liquidation_credit(remaining_margin, *, confirmed, evidence):
    """Use explicit fixture/verified settlement, never invent a fill/insurance loss."""
    require(confirmed and evidence,"liquidation settlement missing")
    credit=dec(remaining_margin)
    require(credit>=0,"negative isolated settlement")
    return credit


def mdd(samples):
    """Partial series helper; official complete schedule uses readiness_v2.nav_snapshots."""
    peak=None; worst=ZERO; last=None
    for at,kind,nav in samples:
        require(at.utcoffset() is not None and (last is None or at>=last),"unordered NAV")
        if last is None:
            require(kind=="start" and nav==SEED_KRW,"missing round start")
        else:
            require(kind in ("hourly","daily","post_fill","end"),"invalid MDD observation")
            if kind=="hourly":
                require((at.minute,at.second,at.microsecond)==(0,0,0),"not an hourly slot")
            if kind=="daily":
                loc=at.astimezone(KST)
                require((loc.hour,loc.minute,loc.second,loc.microsecond)==(7,30,0,0),"not 07:30 KST")
        nav=dec(nav); require(nav>=0,"negative NAV")
        peak=nav if peak is None else max(peak,nav)
        worst=max(worst,(peak-nav)/peak)
        last=at
    require(last is not None,"missing NAV")
    return 100*worst


def audit_state(previous_return_pct, current_return_pct, audited, now):
    """Percentage point delta, also downside; never auto-confirm after deadline."""
    require(now.utcoffset() is not None,"timezone required")
    verify=abs(dec(current_return_pct)-dec(previous_return_pct))>15
    deadline=now.astimezone(KST).replace(hour=21,minute=0,second=0,microsecond=0)
    return ("confirmed" if audited else "overdue_provisional" if now>=deadline else "provisional") if verify else "normal"


def round_points(round_no,rank,*,disqualified=False,ledger_submitted=True):
    require(round_no in (1,2,3) and rank in range(1,6),"invalid round/rank")
    return 0 if disqualified or not ledger_submitted else round_no*(6-rank)


def readiness(*, common_fee_table=False, common_fx=False, exchange_adapter=False,
              official_fixture_pass=False, standardized_ledger=False, disclosed=False):
    flags=locals()
    return {"enabled":all(flags.values()),"missing":[k for k,v in flags.items() if not v]}
