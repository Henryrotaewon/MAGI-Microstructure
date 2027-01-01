"""Isolated main-round rule calculator. No production imports or order routes."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
import fcntl
import json
import os
import tempfile
from preflight import D, ZERO, EXTRA, KST, SEED_KRW, ROUNDS, Fee, require, dec, encode, round_points

RULES_URL = "https://app.notion.com/p/4441dd2a90778165a3e8ed35bfd69d78"
CIRCULATION_URL = "https://app.notion.com/p/4441dd2a90778148a25ae4397cb4d651"
SCHEDULE_NOTICE_URL = "https://app.notion.com/p/4441dd2a9077818bb340e80a5ee1382c"
# Fee schedule and historical shadow ledger identity unchanged; scoring revision separate.
RULES_VERSION = "henry-2026-12-29"
SCORING_RULES_VERSION = "henry-2026-12-29-final-2049"
HOST_MDD_RULES_VERSION = "henry-2026-12-30-0016"
FIXED_RATES = {
    ("upbit", "spot", "KRW"): D("0.0005"),
    ("bithumb", "spot", "KRW"): D("0.0025"),
    ("binance", "linear", "USDT"): D("0.0005"),
    ("okx", "linear", "USDT"): D("0.0005"),
}


def common_fee(venue, product, currency):
    """Only host-confirmed products; others require an approved new version."""
    key = (venue, product, currency)
    require(key in FIXED_RATES, "product fee not confirmed")
    return Fee(venue, product, FIXED_RATES[key], RULES_VERSION, RULES_URL, True)


def execution_cost(venue, product, currency, notional):
    amount = dec(notional, positive=True)
    rate = common_fee(venue, product, currency).rate
    return amount * rate, amount * EXTRA


def final_krw(amount):
    return dec(amount).quantize(D("1"), rounding=ROUND_HALF_UP)


def aware(t):
    require(isinstance(t, datetime) and t.utcoffset() is not None, "aware timestamp required")
    return t.astimezone(KST)


@dataclass(frozen=True)
class MinuteFX:
    """Confirmed fixed preceding 1m candle; immediate acquisition validator."""
    venue: str
    rate: D
    candle_open: datetime
    received_at: datetime
    evidence: str
    primary_failure_evidence: str = ""

    def validate(self, now):
        now, start, received = map(aware, (now, self.candle_open, self.received_at))
        boundary = now.replace(second=0, microsecond=0)
        require(start == boundary - timedelta(minutes=1), "not preceding completed candle")
        require(boundary <= received <= now, "candle unavailable at observation")
        require(self.venue == "upbit" or (self.venue == "bithumb" and self.primary_failure_evidence),
                "fallback requires documented Upbit failure")
        require(bool(self.evidence), "candle evidence required")
        return dec(self.rate, positive=True)


@dataclass(frozen=True)
class RoundWindow:
    number: int
    starts: datetime
    ends: datetime
    approval_ref: str

    def __post_init__(self):
        require(self.number in (1, 2, 3), "invalid round")
        s, e = aware(self.starts), aware(self.ends)
        require(s < e and self.approval_ref, "host schedule evidence required")
        require(all((t.minute, t.second, t.microsecond) == (0,0,0) for t in (s,e)),
                "round boundaries must be on the hour")

    def eligible(self, now, *, explicit_host_start=False, official_test=False,
                 runtime_verified=False, disclosed=False, preliminary_archived=False):
        """Pure gate; cannot start/reset a runner. Defaults fail closed."""
        return bool(self.starts <= aware(now) < self.ends and explicit_host_start
                    and official_test and runtime_verified and disclosed and preliminary_archived)


def schedule(windows=None):
    """Default published schedule, or three explicit nonoverlapping host windows."""
    windows = tuple(windows if windows is not None else
                    (RoundWindow(i, s, e, SCHEDULE_NOTICE_URL) for i,(s,e) in enumerate(ROUNDS,1)))
    require(len(windows)==3 and tuple(w.number for w in windows)==(1,2,3), "three rounds required")
    require(all(a.ends < b.starts for a,b in zip(windows,windows[1:])), "overlap or no audit interval")
    return windows


def nav_snapshots(window, observations, *, complete=False, fills=(), allow_pending_fx=False):
    """Confirmed ranked MDD: start/hour/fill/07:30/end, all required slots.
    fills is the sequence of actual fill timestamps; caller must supply all fills.
    Existing journal bytes remain unchanged; the derived scoring revision is explicit.
    """
    require(bool(observations), "missing snapshots")
    last = None
    peak, worst = SEED_KRW, ZERO
    report = []
    hours = set()
    daily = set()
    seen_fills = []
    for at, kind, nav, fx in observations:
        at = aware(at)
        nav = dec(nav)
        # Only explicitly provided, already-computed KRW NAV may use missing FX.
        # Default remains strict for pinned historical fixtures.
        if fx is None:
            require(allow_pending_fx, "unresolved FX")
        else:
            fx = dec(fx, positive=True)
        require(window.starts <= at <= window.ends and nav >= 0, "out-of-window or negative NAV")
        require(last is None or at >= last, "unordered snapshots")
        if last is None:
            require(kind=="start" and at==window.starts and nav==SEED_KRW, "invalid starting NAV")
        else:
            require(kind in ("hourly","post_fill","daily","end"), "invalid observation kind")
            if kind=="hourly":
                require(window.starts < at < window.ends and at==at.replace(minute=0,second=0,microsecond=0)
                        and at not in hours, "invalid or duplicate hourly snapshot")
                hours.add(at)
            if kind=="daily":
                require(window.starts < at < window.ends and (at.hour,at.minute,at.second,at.microsecond)==(7,30,0,0)
                        and at not in daily, "invalid or duplicate 07:30")
                daily.add(at)
            if kind=="end":
                require(at==window.ends, "wrong end time")
            if kind=="post_fill":
                require(at<window.ends, "fill at/after end")
                seen_fills.append(at)
        if report:
            require(report[-1]["kind"]!="end", "event after end")
        last=at
        peak=max(peak,nav)
        worst=max(worst,(peak-nav)/peak*100)
        report.append(dict(at=at,kind=kind,fx_krw_usdt=fx,nav_krw=nav,
                           peak_krw=peak,drawdown_pct=max(ZERO,(peak-nav)/peak*100)))
    require(seen_fills==[aware(t) for t in fills], "post-fill snapshot mismatch")
    if complete:
        require(report[-1]["kind"]=="end", "missing ending NAV")
        need_hour=set()
        t=window.starts+timedelta(hours=1)
        while t<window.ends:
            need_hour.add(t); t+=timedelta(hours=1)
        require(hours==need_hour, "missing hourly snapshots")
        need_day=set()
        t=window.starts.astimezone(KST).replace(hour=7,minute=30,second=0,microsecond=0)
        while t<window.ends:
            if t>window.starts: need_day.add(t)
            t+=timedelta(days=1)
        require(daily==need_day, "missing daily snapshot")
    return report,worst


@dataclass(frozen=True)
class Result:
    name: str
    nav: D
    mdd_pct: D
    submitted: bool = True
    disqualified: bool = False

    @property
    def return_pct(self):
        return (dec(self.nav)/SEED_KRW-1)*100


def rank_round(number, results):
    """Highest-return group within 1 pp, then MDD; exclude only DQ/missing."""
    require(number in (1,2,3) and len(results)<=5 and len({r.name for r in results})==len(results), "bad results")
    ordered = []
    pending = []
    excluded = []
    for r in results:
        if not r.submitted or r.disqualified:
            excluded.append(r); continue
        require(r.name and dec(r.nav)>=0 and 0<=dec(r.mdd_pct)<=100, "invalid result")
        require(r.nav!=ZERO or r.mdd_pct==100, "zero NAV requires 100% MDD")
        pending.append(r)
    while pending:
        high=max(r.return_pct for r in pending)
        group=[r for r in pending if high-r.return_pct<=1]
        group.sort(key=lambda r:(r.mdd_pct,-r.return_pct))
        # No host rule for exactly identical return AND MDD. Never fabricate a winner.
        require(len({(r.mdd_pct,r.return_pct) for r in group})==len(group), "unresolved exact tie; host decision")
        ordered.extend(group)
        pending=[r for r in pending if r not in group]
    return [(r.name,i,round_points(number,i)) for i,r in enumerate(ordered,1)]+[(r.name,None,0) for r in excluded]


def canonical(obj):
    return json.dumps(obj,default=encode,sort_keys=True,separators=(",",":"),allow_nan=False)


def hash_row(body):
    return sha256(canonical(body).encode()).hexdigest()


class CandidateJournal:
    """Local logical append-only chain with atomic prefix-preserving persistence.
    Stable lock file, fsynced temporary file + atomic replace ensures a failed
    write cannot tear an accepted prefix. Replay verifies all rows. External
    anchor remains required to detect a missing or intentionally truncated tail.
    Not a production ledger/valuation engine.
    """
    def __init__(self, path, window):
        self.path=Path(path)
        self.file_lock=self.path.with_name(self.path.name+".write.lock")
        require(self.path.name==f"aurora-candidate-r{window.number}.jsonl", "isolated candidate path required")
        self.identity=canonical(dict(round=window.number,starts=window.starts,ends=window.ends,approval=window.approval_ref,
                                     rules=RULES_VERSION))

    def _read(self, file):
        file.seek(0)
        rows=[]
        previous=None
        last=None
        for raw in file:
            require(raw.endswith("\n"), "torn journal row")
            try:
                row=json.loads(raw)
                body=row["body"]
                at=aware(datetime.fromisoformat(body["at"]))
                require(row["hash"]==hash_row(body) and body["previous"]==previous
                        and body["seq"]==len(rows)+1 and body["identity"]==self.identity,
                        "journal integrity failure")
                require(last is None or at>=last, "journal time reversed")
            except (KeyError,TypeError,ValueError) as exc:
                raise ValueError("journal verification failure") from exc
            rows.append(row); previous=row["hash"]; last=at
        return rows

    def append(self, at, kind, payload, *, verified=None):
        at=aware(at)
        require(kind in ("trade","snapshot","correction","strategy_change","transfer","funding","liquidation"), "invalid event kind")
        require(bool(payload), "missing event evidence")
        with self.file_lock.open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            rows=[];prefix=b""
            if verified is not None:
                # The portfolio's process-local lease protects the economic
                # state. Still compare the complete persisted byte prefix
                # under the journal lock; never trust an external head alone.
                rows,prefix=verified
                require(self.path.read_bytes()==prefix,"verified journal prefix changed")
                tail=json.loads(prefix[prefix.rfind(b"\n",0,-1)+1:])
                require(tail==rows[-1] and tail["body"]["seq"]==len(rows) and tail["body"]["identity"]==self.identity and tail["hash"]==hash_row(tail["body"]),"verified journal tail mismatch")
            elif self.path.exists():
                with self.path.open("r",encoding="utf-8") as f:rows=self._read(f)
                prefix=self.path.read_bytes()
            require(not rows or at>=aware(datetime.fromisoformat(rows[-1]["body"]["at"])), "journal time reversed")
            body=dict(seq=len(rows)+1,previous=rows[-1]["hash"] if rows else None,
                      identity=self.identity,at=at.isoformat(),kind=kind,payload=payload)
            row=dict(body=body,hash=hash_row(body))
            # Write byte-identical original prefix + one new row. Only the new
            # complete file can become visible after atomic replacement.
            temp=None
            try:
                with tempfile.NamedTemporaryFile(dir=self.path.parent,prefix=self.path.name+".",suffix=".pending",delete=False) as f:
                    temp=f.name; f.write(prefix); f.write((canonical(row)+"\n").encode("utf-8"));f.flush();os.fsync(f.fileno())
                os.replace(temp,self.path);temp=None
                fd=os.open(self.path.parent,os.O_RDONLY)
                try:os.fsync(fd)
                finally:os.close(fd)
            finally:
                if temp is not None:
                    try:os.unlink(temp)
                    except FileNotFoundError:pass
            return row["hash"]

    def replay(self, *, expected_head=None):
        with self.file_lock.open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_SH)
            with self.path.open("r",encoding="utf-8") as f:rows=self._read(f)
        if expected_head is not None:
            require(bool(rows) and rows[-1]["hash"]==expected_head,"journal anchor mismatch")
        return rows


def cost_gate(venue, product, currency, entry, target, stop, *, side, quantity,
              win_probability, slippage_per_side, min_expected_net):
    """Research-only cost-adjusted edge gate using supplied out-of-sample inputs.
    Does not estimate probabilities or send orders; stops may slip further.
    """
    entry,target,stop,quantity=(dec(x,positive=True) for x in (entry,target,stop,quantity))
    p,slip,minimum=map(dec,(win_probability,slippage_per_side,min_expected_net))
    require(side in (1,-1) and 0<=p<=1 and slip>=0 and minimum>=0, "invalid edge inputs")
    require(side*(target-entry)>0 and side*(entry-stop)>0, "target/stop not directional")
    rate=common_fee(venue,product,currency).rate+EXTRA+slip
    winner=quantity*(side*(target-entry)-(entry+target)*rate)
    loser=quantity*(side*(stop-entry)-(entry+stop)*rate)
    ev=p*winner+(1-p)*loser
    return dict(eligible=winner>0 and ev>minimum,net_win=winner,net_loss=loser,expected_net=ev)
