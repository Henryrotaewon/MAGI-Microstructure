"""PAPER risk & dated approval controls for Aurora fixed active BTC pilot."""
from datetime import timedelta,datetime
from decimal import Decimal as D,ROUND_DOWN
import re
from preflight import require,dec,KST
from durable_spot import timestamp as parse_timestamp,normalize
from dot_active_pilot_signal import ID
def timestamp(value):
    return value.astimezone(KST) if isinstance(value,datetime) else parse_timestamp(value)
MARGIN_FRAC=D(".30");NOTIONAL_FRAC=D(".60");MARGIN_KRW=D("1500000");NOTIONAL_KRW=D("3000000")
SPOT_FRAC=D(".40");SPOT_KRW=D("2000000")
LEVERAGE=D(2);STOP=D(".01");TAKE=D(".016");DAILY_LIMIT=D(".02");MDD_LIMIT=D(".08")
MAX_OPENS=4;COOLDOWN=timedelta(minutes=30);MAX_HOLD=timedelta(hours=8)
def policy_enabled(meta):
    p=(meta.get("host_activation") or {}).get("pilot")
    return bool(p and p.get("strategy_id")==ID and p.get("approved") is True)
def validate_pilot(p,at,*,route_current=False):
    require(isinstance(p,dict) and p.get("strategy_id")==ID and p.get("approved") is True and p.get("mode")=="PAPER_ONLY","explicit active PAPER strategy approval absent")
    require(isinstance(p.get("approval_ref"),str) and p["approval_ref"].startswith("https://") and re.fullmatch("[0-9a-f]{40}",p.get("review_commit","")),"active strategy review/approval evidence missing")
    e=p.get("route_evidence")
    require(isinstance(e,dict) and all(e.get(k)==v for k,v in dict(src="upbit",dest="binance",asset="USDT",network="TRC20").items())
            and e.get("withdrawal_enabled") is True and e.get("deposit_enabled") is True,"approved transfer route evidence missing")
    checked=timestamp(e["checked_at"]);require(checked<=at,"future route proof")
    if route_current:
        same=checked.date()==at.astimezone(KST).date()
        # Only a separately explicit host-approved validity deadline may
        # carry the route evidence into the next day (bounded 36 hours).
        valid=p.get("route_valid_until")
        carried=bool(valid and checked<=at<=timestamp(valid)<=checked+timedelta(hours=36))
        require(same or carried,"same-day or explicitly host-valid route confirmation required")
    return p
def baseline_and_limits(samples,at,starts):
    samples=[x for x in samples if timestamp(x["at"])<=at and x.get("nav_krw") is not None]
    day=max(starts,at.astimezone(KST).replace(hour=0,minute=0,second=0,microsecond=0))
    finals=[x for x in samples if not x.get("provisional",False)]
    first=[x for x in finals if timestamp(x["at"])==day]
    if not first or not finals:return dict(ready=False,reason="day opening or final valuation missing")
    latest=max(finals,key=lambda x:timestamp(x["at"]));start=D(str(first[-1]["nav_krw"]))
    if start<=0:return dict(ready=False,reason="zero NAV")
    nav=D(str(latest["nav_krw"]));fx=latest.get("fx")
    if not fx or D(str(fx))<=0:return dict(ready=False,reason="final FX unavailable")
    ordered=sorted(samples,key=lambda x:timestamp(x["at"]));peak=D(0);worst=D(0)
    for x in ordered:
        v=D(str(x["nav_krw"]));peak=max(peak,v)
        if peak:worst=max(worst,(peak-v)/peak)
    daily_low=min([D(str(x["nav_krw"])) for x in samples if timestamp(x["at"])>=day] or [nav])
    blocked=(start-daily_low)/start>=DAILY_LIMIT or worst>=MDD_LIMIT or nav<=0
    return dict(ready=not blocked,reason="risk cap" if blocked else "ok",nav=nav,fx=D(str(fx)),day_start=start,peak=peak,drawdown=worst,
                daily_low=daily_low,latest_at=timestamp(latest["at"]),margin_cap=min(MARGIN_KRW,max(D(0),nav*MARGIN_FRAC)),notional_cap=min(NOTIONAL_KRW,max(D(0),nav*NOTIONAL_FRAC)),spot_cap=min(SPOT_KRW,max(D(0),nav*SPOT_FRAC)))
def spot_exposed(balances):
    return any(v=="upbit" and a not in ("KRW","USDT") and D(str(q))>0 for v,a,q in balances)
def opening_allowed(open_times,last_exit,at):
    day=at.astimezone(KST).date()
    return sum(timestamp(x).date()==day for x in open_times)<MAX_OPENS and (last_exit is None or at-timestamp(last_exit)>=COOLDOWN)
def spot_exit_reason(a,p,bid,at,ends,lim,krw,wallet):
    if p.get("exit_pending"):return p["exit_pending"]
    move=bid/dec(p["entry"],positive=True)-1
    if move<=-STOP:return "pilot-spot-exit:stop"
    if move>=TAKE:return "pilot-spot-exit:take"
    if at-timestamp(p["opened"])>=MAX_HOLD:return "pilot-spot-exit:time"
    if at>=ends-timedelta(minutes=10):return "pilot-spot-exit:round_end"
    latest=a.get("latest")
    if latest and latest["side"]<0 and timestamp(latest["observed"])>=timestamp(p["opened"]):return "pilot-spot-exit:opposite"
    if lim.get("reason")=="risk cap":return "pilot-spot-exit:portfolio_limit"
    if lim.get("fx") and lim.get("day_start") and lim.get("peak"):
        nav=krw+dec(p["qty"])*bid*(D(1)-D(".001"))+wallet*lim["fx"]
        if (lim["day_start"]-nav)/lim["day_start"]>=DAILY_LIMIT or (lim["peak"]-nav)/lim["peak"]>=MDD_LIMIT:return "pilot-spot-exit:live_limit"
    return None
def futures_exit_reason(a,p,mp,at,ends,lim,krw,wallet):
    if a.get("exit_pending"):return a["exit_pending"]
    move=D(p["side"])*(mp-dec(p["entry"]))/dec(p["entry"])
    if move<=-STOP:return "pilot protective mark stop 1%"
    if move>=TAKE:return "pilot take profit mark trigger 1.6%"
    if at-timestamp(p["opened"])>=MAX_HOLD:return "pilot holding limit 8h"
    if at>=ends-timedelta(minutes=10):return "pilot round close risk reduction"
    latest=a.get("latest")
    if latest and latest["side"]==-p["side"] and timestamp(latest["observed"])>=timestamp(p["opened"]):return "pilot opposite breadth"
    if lim.get("reason")=="risk cap":return "pilot portfolio loss limit"
    if lim.get("fx") and lim.get("day_start") and lim.get("peak"):
        notional=dec(p["qty"])*mp
        equity=wallet+max(D(0),dec(p["margin"])+D(p["side"])*dec(p["qty"])*(mp-dec(p["entry"]))-notional*D(".001"))
        nav=krw+equity*lim["fx"]
        if (lim["day_start"]-nav)/lim["day_start"]>=DAILY_LIMIT or (lim["peak"]-nav)/lim["peak"]>=MDD_LIMIT:return "pilot estimated live portfolio loss limit"
    return None
