"""Host 2026-12-30 16:26 KST PAPER cost policy; no orders or activation.
Official data always wins. A missing rate is an explicitly evidenced model
assumption, not an inferred exchange specification. Historic v3 is untouched.
"""
from datetime import datetime
from decimal import ROUND_DOWN
from preflight import D, dec, require, age, LinearTerms
from readiness_v2 import aware, canonical
from durable_spot import timestamp, normalize
from host_product_policy_1539 import (https_url, next_day_0900,
                                      withdrawal_params as official_withdrawal)
from host_round_policy import HOST_TRANSFER_DURATION, check_transfer_policy, HostTransferBook

POLICY = "henry-2026-12-30-1626-cost-fallback"
CIRCULATION = "https://app.notion.com/p/4461dd2a907781a4a703e8a7fcc5437c"
DECISION = datetime.fromisoformat("2026-12-30T16:26:00+09:00")
DEFAULT_WITHDRAWAL_USDT = D("2")
DEFAULT_MMR = D("0.025")
UNVERIFIED = "공식 수치 확인 불가·공통값 적용"

def _checked(e, identity, at, *, official):
    require(isinstance(e,dict) and e.get("official") is official, "rate evidence missing")
    require(all(e.get(k)==v for k,v in identity.items()), "rate evidence identity mismatch")
    https_url(e.get("url"))
    checked=timestamp(e["checked_at"])
    require(checked<=at,"future rate evidence")
    if not official:
        require(isinstance(e.get("reason"),str) and bool(e["reason"].strip()),"unavailability evidence required")
        require(e.get("status")=="unavailable", "no arbitrary fallback")
    return checked

def _source(official, unavailable, identity, at, *, prior_fallback=False, reported_at=None):
    """An official observation cannot be silently ignored. If a fallback is
    already in force in a live round, the newly published official value
    takes effect next day 09:00 KST; past events retain their own inputs."""
    at=aware(at); require(at>=DECISION,"policy not yet applicable")
    if official is not None:
        checked=_checked(official,identity,at,official=True)
        if prior_fallback:
            require(reported_at is not None,"official replacement requires publication")
            reported=timestamp(reported_at)
            require(checked<=reported<=at,"invalid replacement publication time")
            effective=next_day_0900(reported)
            if at<effective:
                require(unavailable is not None,"previous fallback evidence required")
                _checked(unavailable,identity,at,official=False)
                require(timestamp(unavailable["checked_at"])<=checked,"fallback cannot postdate official confirmation")
                return unavailable, False, effective
            return official,True,effective
        return official,True,checked
    require(not prior_fallback or reported_at is None,"replacement missing official source")
    _checked(unavailable,identity,at,official=False)
    return unavailable,False,DECISION

def withdrawal_params(*,src,dest,asset,network,qty,at,evidence,prior_fallback=False,reported_at=None):
    at=aware(at); qty=dec(qty,positive=True)
    ident=dict(venue=src,asset=asset,network=network)
    require(src!=dest and bool(network),"invalid route")
    require(all(evidence.get(k)==v for k,v in dict(src=src,dest=dest,asset=asset,network=network).items()),"route evidence mismatch")
    official=evidence.get("official_withdrawal_fee")
    chosen,known,effective=_source(official,evidence.get("withdrawal_fee_unavailable"),
                             ident,at,prior_fallback=prior_fallback,reported_at=reported_at)
    meta=dict(policy=POLICY,source=chosen["url"],checked_at=chosen["checked_at"],
              status="official" if known else UNVERIFIED, effective_at=effective,
              replacement_reported_at=reported_at, prior_fallback=prior_fallback)
    if known:
        got=official_withdrawal(src=src,dest=dest,asset=asset,network=network,qty=qty,at=at,evidence=evidence)
        got["evidence"]["host_fee_policy"]=meta;got["policy"]=POLICY
        return got
    if asset=="USDT":
        rate=D(1); conversion=None
    else:
        conversion=evidence.get("asset_usdt_price")
        require(isinstance(conversion,dict) and conversion.get("asset")==asset and conversion.get("quote")=="USDT"
                and isinstance(conversion.get("venue"),str) and conversion["venue"].strip()
                and conversion.get("verified") is True,"transfer conversion price identity missing")
        https_url(conversion.get("url"))
        age(at,timestamp(conversion["observed_at"]))
        rate=dec(conversion["price"],positive=True)
    total=DEFAULT_WITHDRAWAL_USDT/rate
    require(qty>total,"fee consumes transfer")
    require(qty>=dec(evidence.get("minimum_withdrawal"),positive=True) and
            qty-total>=dec(evidence.get("minimum_deposit"),positive=True),"route minimum not met")
    meta.update(default_usdt=DEFAULT_WITHDRAWAL_USDT,asset_usdt=rate,conversion=conversion)
    ev=dict(evidence,fee_asset=asset,fee_qty=total,fee_ref=CIRCULATION,host_fee_policy=meta)
    params=dict(src=src,dest=dest,asset=asset,network=network,fee=total,enabled=True,
                evidence=ev,arrival=at+HOST_TRANSFER_DURATION)
    check_transfer_policy(normalize(params),at)
    return dict(params,qty=qty,net_qty=qty-total,score_eligible=False,policy=POLICY)

class CostPolicyTransferBook(HostTransferBook):
    """Independent PAPER ledger entry and replay of selected 16:26 fee input.
    Limited to previously supported domestic venues; other corridors require
    a separately verified ledger/capital adapter. Never rewrites old rows."""
    def transfer_with_cost(self,id,transfer_id,*,src,dest,asset,network,qty,at,evidence,prior_fallback=False,reported_at=None):
        raw=dict(src=src,dest=dest,asset=asset,network=network,qty=qty,evidence=evidence,
                 prior_fallback=prior_fallback,reported_at=reported_at)
        out=withdrawal_params(at=at,**raw)
        params={k:out[k] for k in ("src","dest","asset","network","qty","fee","enabled","evidence","arrival")}
        return self.submit(id,"transfer",dict(params,transfer_id=transfer_id,host_cost_input=raw),at)
    def _apply(self,book,command,params,at):
        if command=="transfer":
            require(isinstance(params.get("host_cost_input"),dict),"16:26 transfer fee inputs required")
            check=withdrawal_params(at=at,**params["host_cost_input"])
            require(all(normalize(check[k])==normalize(params[k]) for k in
                        ("src","dest","asset","network","qty","fee","enabled","evidence","arrival")),"transfer fee replay mismatch")
        return super()._apply(book,command,params,at)

def maintenance(*,trade_venue,price_venue,symbol,notional,at,official=None,unavailable=None,
                prior_fallback=False,reported_at=None,arbitrage=False):
    at=aware(at);n=dec(notional,positive=True)
    require(trade_venue==price_venue or (trade_venue=="binance" and not arbitrage),"invalid derivative source")
    identity=dict(venue=price_venue,symbol=symbol,settle="USDT")
    value,known,effective=_source(official,unavailable,identity,at,prior_fallback=prior_fallback,reported_at=reported_at)
    if known:
        require(value.get("formula") in ("notional_times_rate","notional_times_rate_less_deduction"),
                "unsupported official formula")
        lo,hi=dec(value.get("notional_min")),dec(value.get("notional_max"),positive=True)
        require(0<=lo<=n<=hi,"notional outside verified tier")
        rate=dec(value["rate"],positive=True); require(rate<1,"invalid MMR")
        deduction=dec(value.get("deduction",0))
        require(deduction>=0 and (value["formula"]!="notional_times_rate" or deduction==0),"invalid deduction")
        require(value["formula"]!="notional_times_rate_less_deduction" or "deduction" in value,"official deduction missing")
    else:
        rate=DEFAULT_MMR; deduction=D(0)
    mm=n*rate-deduction; require(mm>=0,"invalid maintenance amount")
    return dict(policy=POLICY,trade_venue=trade_venue,price_venue=price_venue,symbol=symbol,
                notional=n,rate=rate,deduction=deduction,maintenance=mm,
                status="official" if known else UNVERIFIED,source=value["url"],
                checked_at=value["checked_at"],effective_at=effective,
                replacement_reported_at=reported_at,prior_fallback=prior_fallback,
                evidence=value,score_eligible=False)

def isolated_assessment(*,terms,at,requested_qty,leverage,side,entry,mark,margin,accrued_funding,
                        liquidation_fee,mark_evidence,funding_evidence,official=None,unavailable=None,prior_fallback=False,reported_at=None,arbitrage=False):
    """PAPER isolated linear one-way threshold, not an actual liquidation fill.
    Independently verified contract unit/lot/limits, mark and fee evidence
    are required even when MMR uses the host assumption."""
    at=aware(at);require(side in (-1,1),"bad side")
    require(terms.get("verified") is True and terms.get("settle")=="USDT" and
            terms.get("mode")=="isolated_one_way","independently verified isolated linear terms required")
    https_url(terms.get("url"));age(at,timestamp(terms["checked_at"]),600)
    require(liquidation_fee.get("official") is True and liquidation_fee.get("venue")==terms["price_venue"]
            and liquidation_fee.get("symbol")==terms["symbol"],"liquidation fee source mismatch")
    https_url(liquidation_fee.get("url"));require(timestamp(liquidation_fee["checked_at"])<=at,"future liquidation fee")
    fee=dec(liquidation_fee["rate"]);require(0<=fee<1,"invalid liquidation fee")
    for evidence in (mark_evidence,funding_evidence):
        require(evidence.get("verified") is True and evidence.get("venue")==terms["price_venue"]
                and evidence.get("symbol")==terms["symbol"],"mark or funding evidence identity mismatch")
        https_url(evidence.get("url"))
    age(at,timestamp(mark_evidence["observed_at"]))
    require(mark_evidence.get("kind")=="mark_price" and dec(mark_evidence.get("mark"),positive=True)==dec(mark,positive=True),"actual mark required")
    require(funding_evidence.get("kind") in ("realized_funding_total","no_settlement_due")
            and timestamp(funding_evidence["checked_at"])<=at
            and dec(funding_evidence.get("amount"))==dec(accrued_funding),"realized funding evidence required")
    require(funding_evidence["kind"]!="no_settlement_due" or dec(accrued_funding)==0,"funding not yet due")
    units,lot=dec(terms["unit"],positive=True),dec(terms["lot"],positive=True)
    qty=(dec(requested_qty,positive=True)/units/lot).to_integral_value(rounding=ROUND_DOWN)*lot*units
    e,m=dec(entry,positive=True),dec(mark,positive=True)
    scope=dict(trade_venue=terms["trade_venue"],price_venue=terms["price_venue"],symbol=terms["symbol"],
               at=at,official=official,unavailable=unavailable,prior_fallback=prior_fallback,
               reported_at=reported_at,arbitrage=arbitrage)
    opening=maintenance(notional=qty*e,**scope);current=maintenance(notional=qty*m,**scope)
    # Actual leverage and contract limits remain independent of missing MMR.
    lt=LinearTerms(terms["trade_venue"],terms["price_venue"],terms["symbol"],units,lot,
                   dec(terms["min_contracts"],positive=True),dec(terms["max_contracts"],positive=True),
                   dec(terms["max_leverage"],positive=True),opening["rate"],
                   timestamp(terms["checked_at"]),terms["url"])
    lev=dec(leverage,positive=True)
    require(lt.quantity(requested_qty,lev,at,arbitrage=arbitrage)==qty,"contract quantity mismatch")
    collateral=dec(margin,positive=True)
    require(collateral>=qty*e/lev,"insufficient initial collateral")
    equity=collateral+side*qty*(m-e)+dec(accrued_funding)
    reserve=qty*m*fee
    return dict(policy=POLICY,qty=qty,entry_maintenance=opening,maintenance=current,
                liquidation_reserve=reserve,margin_equity=equity,liquidation_trigger=equity<=current["maintenance"]+reserve,
                actual_settlement=None,score_eligible=False,terms_evidence=terms,liquidation_fee_evidence=liquidation_fee,
                mark_evidence=mark_evidence,funding_evidence=funding_evidence)
