"""Host 15:48 KST: domestic free-to-claim discount rates only.
Preserve 15:39 overseas policy and immutable official v3/legacy fee calculation.
No actual coupon claim, account login, or real/official execution.
"""
from preflight import D,Fee,EXTRA,require,dec
from readiness_v2 import RULES_URL,aware
from durable_spot import timestamp
import host_product_policy_1539 as prior
POLICY="henry-2026-12-30-1548-domestic-fees"
DOMESTIC={"upbit":D(".0005"),"bithumb":D(".0004"),"coinone":D(0),"digitalx":D(0)}
DOCS={
 "upbit":"https://www.upbit.com/service_center/fees",
 "bithumb":"https://support.bithumb.com/hc/ko/articles/51131586657689",
 "coinone":"https://coinone.co.kr/info/notice/5695",
 "digitalx":"https://lightning.digitalx.miraeasset.com/faq/list/?article=4lpWMBdRhU8vdHQmTzexnv&category=5g0X7z6GV6LWX2DAgiyJT7"}
def listed_domestic(p):return p.venue in DOMESTIC and p.quote=="KRW" and p.kind=="spot"
def base_fee(p):return DOMESTIC[p.venue] if listed_domestic(p) else prior.base_fee(p)
def fee_at(p,evidence,at):
    if not listed_domestic(p):return prior.official_rate(p,evidence,at)
    require(evidence.get("product")==p.json() and evidence.get("official") is True,"official domestic product/fee evidence missing")
    require(evidence.get("basis")=="host_free_publicly_available_discount","wrong domestic fee basis")
    require(evidence.get("no_volume_or_token_discount") is True,"disallowed volume/token discount")
    require(evidence.get("execution_mode")=="paper_manual_equivalent","no authenticated trading/API discount")
    prior.https_url(evidence.get("url"));require(timestamp(evidence["checked_at"])<=aware(at),"future fee evidence")
    require(dec(evidence["rate"])==DOMESTIC[p.venue],"domestic rate inconsistent with host")
    return DOMESTIC[p.venue]
def domestic_fee(p,evidence,at):
    require(listed_domestic(p),"not a domestic KRW market")
    return Fee(p.venue,"spot",fee_at(p,evidence,at),POLICY,evidence["url"],True)
def execution_cost(p,evidence,notional,at):
    n=dec(notional,positive=True);r=fee_at(p,evidence,at)
    return dict(product=p.json(),standard_rate=r,standard_taker=n*r,host_extra=n*EXTRA,total=n*(r+EXTRA),policy=POLICY,score_eligible=False)
def validate_admission(record,window):
    return prior.validate_admission(record,window,policy=POLICY,rate_resolver=fee_at,base_resolver=base_fee)
def registry(path,window):return prior.ProductAdmissionJournal(path,window,validator=validate_admission)
