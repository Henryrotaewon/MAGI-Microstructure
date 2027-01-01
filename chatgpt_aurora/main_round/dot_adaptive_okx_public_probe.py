"""Isolated NON-SCORED public-data product-switch connectivity proof."""
import json,urllib.request
from datetime import datetime,timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from preflight import require
from dot_public_capture import Archive,capture_public,NoRedirect
from dot_adaptive_okx_research import AdaptiveResearch
from test_dot_binance_derivative_ledger import funded
def now():return datetime.now(timezone.utc)
def main(root):
    root.mkdir(parents=True,exist_ok=True);a=Archive(root/"raw");b,_,_=funded();r=AdaptiveResearch(b,a)
    url="https://www.okx.com/api/v5/market/tickers?instType=SWAP"
    with urllib.request.build_opener(NoRedirect).open(urllib.request.Request(url,headers={"User-Agent":"MAGI-AURORA-PublicDataProbe/1.0","Accept":"application/json"}),timeout=8) as resp:
        raw=resp.read(2000000);require(resp.status==200,"ticker unavailable")
    (root/"universe.json").write_bytes(raw);x=json.loads(raw)
    require(x["code"]=="0","ticker unavailable")
    universe=[]
    for v in x["data"]:
        try:
            if v["instId"].endswith("-USDT-SWAP") and D(v["open24h"])>0 and D(v["volCcy24h"])>0:
                universe.append((v["instId"],D(v["last"])*D(v["volCcy24h"]),D(v["last"])/D(v["open24h"])-1))
        except Exception:continue
    liquid=sorted(universe,key=lambda z:z[1],reverse=True)[:50]
    selected=[(max(liquid,key=lambda z:z[2]),1),(min(liquid,key=lambda z:z[2]),-1)]
    results=[]
    for (m,volume,move),side in selected:
        require(side*move>0,"directional sample unavailable")
        capture=lambda kind:capture_public(a,"okx",kind,m)
        with ThreadPoolExecutor(max_workers=2) as ex:iref,tref=ex.map(capture,("instrument","tiers"))
        admission=r.admit(m,iref,tref,now(),normal_fee=".0005")
        signal=now()
        with ThreadPoolExecutor(max_workers=3) as ex:q,mk,fs=ex.map(capture,("swap_book","mark","funding_schedule"))
        out=r.open(m,signal=signal,at=now(),book_ref=q,mark_ref=mk,schedule_ref=fs,side=side,budget_usdt="100",leverage=3,reason="NON_SCORED_CONNECTIVITY_PROBE")
        signal=now()
        with ThreadPoolExecutor(max_workers=2) as ex:q,mk=ex.map(capture,("swap_book","mark"))
        closed=r.reduce(m,signal=signal,at=now(),book_ref=q,mark_ref=mk,reason="NON_SCORED_CONNECTIVITY_CLOSE")
        results.append(dict(admission=admission,open=out,closed=closed,observed_24h_move=move))
        print(json.dumps(dict(market=m,side=side,market_count=len(universe),contracts=str(out["contracts"]),face=str(out["face"]),pnl=str(closed["pnl"]),score_eligible=False),default=str),flush=True)
    require(not any(e.pos for e in r.e.values()),"residual exposure")
    (root/"result.json").write_text(json.dumps(dict(score_eligible=False,fixture_capital=True,actual_public_quotes=True,not_profitability_evidence=True,records=results,ledger=[json.loads(v) for v in b.rows]),default=str,ensure_ascii=False))
if __name__=="__main__":
    import sys
    main(Path(sys.argv[1]))
