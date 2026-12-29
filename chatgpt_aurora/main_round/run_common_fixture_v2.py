"""Common fixture v2 candidate. Confirmed rules, synthetic scenarios;
no official certification until all participants compare the same version."""
import json,argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from datetime import datetime,timedelta,timezone
from preflight import D,SEED_KRW,require,Blocked,Quote,sync_pair
from readiness_v2 import SCORING_RULES_VERSION,RoundWindow,Result,nav_snapshots,rank_round,canonical
from run_common_fixture_draft import run_spot,run_derivative,exact
from dot_public_capture import Archive,Capture,url_for
from dot_fx_grace import grace_fx

def mdd_case(c,base):
    # 24h fixture with every hourly and daily required slot.
    w=RoundWindow(1,base,base+timedelta(hours=c["duration_hours"]),"synthetic")
    outcomes=[]
    for p in c["competitors"]:
        obs=[(base,"start",SEED_KRW,D(c["fx"]))]
        for h in range(1,c["duration_hours"]):
            at=base+timedelta(hours=h)
            obs.append((at,"hourly",D(p["hourly_overrides"].get(str(h),"5000000")),D(c["fx"])))
        daily=base+timedelta(hours=22,minutes=30)
        obs.append((daily,"daily",D(p["daily_nav"]),D(c["fx"])))
        obs.append((w.ends,"end",D(p["end_nav"]),D(c["fx"])))
        obs.sort(key=lambda r:r[0])
        report,mdd=nav_snapshots(w,obs,complete=True)
        exact(mdd,p["expected_mdd"],"ranked MDD")
        outcomes.append(Result(p["name"],D(p["end_nav"]),mdd))
    order=[r[0] for r in rank_round(1,outcomes)]
    assert order==c["expected_order"],"unexpected rank"
    return dict(id=c["id"],passed=True,order=order,mdd={r.name:r.mdd_pct for r in outcomes})

def fx_case(c,base):
    def t(ms):return base+timedelta(milliseconds=ms)
    with TemporaryDirectory() as root:
        a=Archive(root)
        def capture(data,venue):
            start=t(data["candle_start_ms"]).astimezone(timezone.utc)
            raw=json.dumps([dict(market="KRW-USDT",candle_date_time_utc=start.replace(tzinfo=None).isoformat(),
                timestamp=int((start+timedelta(seconds=30)).timestamp()*1000),trade_price=data["rate"])]).encode() if data["status"]==200 else b"{}"
            return a.save(Capture(venue,"fx","KRW-USDT",url_for(venue,"fx","KRW-USDT"),
                t(data["requested_ms"]),t(data["received_ms"]),data["status"],raw,
                "" if data["status"]==200 else "synthetic HTTP "+str(data["status"])))
        p=capture(c["primary"],"upbit");f=capture(c["fallback"],"bithumb") if "fallback" in c else None
        try:
            result=grace_fx(a,p,base,t(c["finalized_ms"]),f)
            assert not c.get("blocked"),"expected FX block"
            exact(result.rate,c["expected_rate"],"FX rate")
            return dict(id=c["id"],passed=True,blocked=False,rate=result.rate,venue=result.venue)
        except Blocked as e:
            if not c.get("blocked"):raise
            return dict(id=c["id"],passed=True,blocked=True,reason=str(e))

def run(path):
    raw=Path(path).read_bytes();v=json.loads(raw)
    require(v["status"]=="PROPOSAL_NOT_OFFICIAL" and v["rules_version"]==SCORING_RULES_VERSION,"only v2 draft")
    require(D(v["initial_cash_krw"])==SEED_KRW and D(v["final_krw_tolerance"])==1,"invalid fixed seed/tolerance")
    base=datetime.fromisoformat(v["base_time"]);tol=D(1)
    allcases=v["spot_cases"]+v["derivative_cases"]+v["mdd_cases"]+v["fx_cases"]
    require(len({c["id"] for c in allcases})==len(allcases),"duplicate fixture case")
    results=[run_spot(c,base,tol,strict_exchange_skew=False) for c in v["spot_cases"]]
    results += [run_derivative(c,base,tol) for c in v["derivative_cases"]]
    results += [mdd_case(c,base) for c in v["mdd_cases"]]+[fx_case(c,base) for c in v["fx_cases"]]
    return dict(version=v["version"],rules_version=SCORING_RULES_VERSION,fixture_sha256=sha256(raw).hexdigest(),
                draft_passed=len(results),official_fixture_pass=False,score_eligible=False,results=results)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("fixture",nargs="?",default=str(Path(__file__).with_name("common_fixture_v2_draft.json")))
    print(canonical(run(p.parse_args().fixture)))
