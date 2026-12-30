from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import copy,json,subprocess,sys,unittest
from preflight import D,KST,Blocked
from readiness_v2 import canonical
from host_cost_policy_1626 import *
from test_durable_spot import T,W,q,at,signal

def dt(day,h,m=0):return datetime(2027,1,day,h,m,tzinfo=KST)
NOW=dt(3,10); CHECK=dt(3,9); URL="https://example.invalid/fixture"
def unavailable(**identity):
    return dict(identity,official=False,status="unavailable",reason="synthetic inaccessible official table",url=URL,checked_at=CHECK.isoformat())
def official(**identity):
    return dict(identity,official=True,url=URL,checked_at=CHECK.isoformat())
def route(asset="USDT"):
    return dict(src="upbit",dest="bithumb",asset=asset,network="synthetic",withdrawal_enabled=True,deposit_enabled=True,
                withdrawal_ref=URL,deposit_ref=URL,checked_at=CHECK.isoformat(),minimum_withdrawal="0.001",
                minimum_deposit="0.001",withdrawal_fee_unavailable=unavailable(venue="upbit",asset=asset,network="synthetic"))
def cost(e,at=NOW,qty="100",**more):
    return withdrawal_params(src=e["src"],dest=e["dest"],asset=e["asset"],network=e["network"],qty=qty,at=at,evidence=e,**more)
ID=dict(venue="okx",symbol="BTC/USDT",settle="USDT")
def actual_mmr(rate=".004",deduction="0",**changes):
    return dict(official(**ID),rate=rate,deduction=deduction,formula="notional_times_rate_less_deduction",notional_min="0",notional_max="100000",**changes)
def mm(at=NOW,**kw):
    return maintenance(trade_venue="binance",price_venue="okx",symbol=ID["symbol"],notional="1000",at=at,**kw)
def risk(**changes):
    kw=dict(terms=dict(verified=True,trade_venue="binance",price_venue="okx",symbol=ID["symbol"],settle="USDT",
                     mode="isolated_one_way",unit="1",lot="1",min_contracts="1",max_contracts="100",
                     max_leverage="100",url=URL,checked_at=NOW.isoformat()),
            at=NOW,requested_qty="10",leverage="20",side=1,entry="100",mark="97",margin="50",accrued_funding="0",
            liquidation_fee=dict(official(venue="okx",symbol=ID["symbol"]),rate=".0005"),unavailable=unavailable(**ID),
            mark_evidence=dict(verified=True,venue="okx",symbol=ID["symbol"],kind="mark_price",mark="97",observed_at=NOW.isoformat(),url=URL),
            funding_evidence=dict(verified=True,venue="okx",symbol=ID["symbol"],kind="no_settlement_due",amount="0",checked_at=NOW.isoformat(),url=URL))
    kw.update(changes);return kw
class Host1626(unittest.TestCase):
    def test_default_2_5_percent_and_zero_deduction(self):
        v=mm(unavailable=unavailable(**ID))
        self.assertEqual((v["rate"],v["maintenance"],v["deduction"]),(D(".025"),D(25),D(0)))
        self.assertEqual(v["status"],UNVERIFIED);self.assertFalse(v["score_eligible"])
    def test_official_lower_higher_and_deduction(self):
        for rate,target in ((".004","3"),(".05","49")):
            v=mm(official=actual_mmr(rate,"1"),unavailable=unavailable(**ID))
            self.assertEqual(v["maintenance"],D(target));self.assertEqual(v["status"],"official")
    def test_missing_wrong_symbol_invalid_tier(self):
        for kw in ({},{'unavailable':unavailable(venue="binance",symbol="BTC/USDT",settle="USDT")},
                   {'official':dict(actual_mmr(),notional_max="999"),'unavailable':unavailable(**ID)},
                   {'official':dict(actual_mmr(),rate="0"),'unavailable':unavailable(**ID)}):
            with self.assertRaises(Blocked):mm(**kw)
    def test_source_venue_arbitrage_excluded(self):
        self.assertEqual(mm(unavailable=unavailable(**ID))["price_venue"],"okx")
        with self.assertRaises(Blocked):mm(unavailable=unavailable(**ID),arbitrage=True)
    def test_official_09_replacement_no_backdate(self):
        rep=dt(3,15).isoformat();kw=dict(official=actual_mmr(),unavailable=unavailable(**ID),prior_fallback=True,reported_at=rep)
        self.assertEqual(mm(at=dt(4,8,59),**kw)["rate"],DEFAULT_MMR)
        self.assertEqual(mm(at=dt(4,9),**kw)["rate"],D(".004"))
        with self.assertRaises(Blocked):mm(at=dt(3,14),**kw)
    def test_2_usdt_deduct_once(self):
        got=cost(route());self.assertEqual(got["fee"],D(2)); self.assertEqual(got["net_qty"],D(98))
        self.assertEqual(got["arrival"],NOW+timedelta(minutes=15))
        self.assertEqual(got["evidence"]["host_fee_policy"]["status"],UNVERIFIED)
    def test_official_withdrawal_zero_and_higher(self):
        e=route()
        for f in ("0","3"):
            e["official_withdrawal_fee"]=dict(official(venue="upbit",asset="USDT",network="synthetic"),fixed=f,rate="0")
            self.assertEqual(cost(e)["fee"],D(f))
    def test_non_usdt_conversion_at_send(self):
        e=route("BTC");e["asset_usdt_price"]=dict(asset="BTC",quote="USDT",venue="gate",verified=True,price="50000",observed_at=NOW.isoformat(),url=URL)
        self.assertEqual(cost(e,qty=".01")["fee"],D(".00004"))
        e["asset_usdt_price"]["observed_at"]=(NOW-timedelta(seconds=6)).isoformat()
        with self.assertRaises(Blocked):cost(e,qty=".01")
    def test_transfer_disabled_or_minimum_or_missing_proof_blocks(self):
        for delta in (dict(deposit_enabled=False),dict(minimum_deposit="99"),dict(withdrawal_fee_unavailable=None)):
            with self.assertRaises(Blocked):cost(dict(route(),**delta))
        with self.assertRaises(Blocked):cost(route(),qty="2")
        with self.assertRaises(Blocked):cost(route("BTC"),qty="1")
    def test_transfer_replacement_boundary(self):
        e=route();e["official_withdrawal_fee"]=dict(official(venue="upbit",asset="USDT",network="synthetic"),fixed="0",rate="0")
        kw=dict(prior_fallback=True,reported_at=dt(3,15).isoformat())
        self.assertEqual(cost(e,at=dt(4,8,59),**kw)["fee"],D(2));self.assertEqual(cost(e,at=dt(4,9),**kw)["fee"],D(0))
    def test_isolated_2_5_changes_trigger_with_separate_fee(self):
        v=isolated_assessment(**risk())
        self.assertEqual(v["maintenance"]["maintenance"],D("24.25"));self.assertEqual(v["liquidation_reserve"],D(".4850"))
        self.assertEqual(v["margin_equity"],D(20));self.assertTrue(v["liquidation_trigger"]);self.assertIsNone(v["actual_settlement"])
        official_v=isolated_assessment(**risk(official=actual_mmr()))
        self.assertFalse(official_v["liquidation_trigger"])
    def test_independent_leverage_and_fee_remain_gates(self):
        for updates in (dict(leverage="40"),dict(leverage="200"),dict(liquidation_fee=dict(official=False)),
                        dict(terms={**risk()["terms"],"verified":False})):
            with self.assertRaises(Blocked):isolated_assessment(**risk(**updates))
    def test_mark_and_funding_proof_are_independent(self):
        for changes in (dict(mark_evidence={**risk()["mark_evidence"],"venue":"binance"}),
                        dict(mark_evidence={**risk()["mark_evidence"],"mark":"96"}),
                        dict(accrued_funding="-1"),
                        dict(mark_evidence={**risk()["mark_evidence"],"observed_at":(NOW-timedelta(seconds=6)).isoformat()})):
            with self.assertRaises(Blocked):isolated_assessment(**risk(**changes))
    def test_forward_calculator_entrypoint(self):
        with TemporaryDirectory() as td:
            p=Path(td)/"inputs.json";p.write_text(canonical(risk()))
            out=json.loads(subprocess.check_output([sys.executable,"round_entrypoint.py","paper-isolated-risk",str(p)],text=True))
            self.assertEqual(out["maintenance"]["rate"],"0.025");self.assertTrue(out["liquidation_trigger"])
            r=route()
            p.write_text(canonical(dict(src=r["src"],dest=r["dest"],asset=r["asset"],network=r["network"],qty="100",at=NOW,evidence=r)))
            out=json.loads(subprocess.check_output([sys.executable,"round_entrypoint.py","paper-transfer-cost",str(p)],text=True))
            self.assertEqual(D(out["net_qty"]),D(98))
    def test_new_ledger_replays_and_locks(self):
        with TemporaryDirectory() as td:
            path=Path(td)/"aurora-candidate-r1.jsonl";b=CostPolicyTransferBook(path,W)
            book=q(asset="USDT");b.spot("buy",book,"buy",D(10),at(book),signal(book))
            depart=T+timedelta(seconds=3);e=route();e["checked_at"]=depart.isoformat();e["withdrawal_fee_unavailable"]["checked_at"]=depart.isoformat()
            out,h=b.transfer_with_cost("lock","transfer",src="upbit",dest="bithumb",asset="USDT",network="synthetic",qty="10",at=depart,evidence=e)
            self.assertEqual(D(out["pending"][0]["amount"]),D(8));self.assertEqual(D(out["pending"][0]["fee"]),D(2))
            b2=CostPolicyTransferBook(path,W);self.assertEqual(b2.replay(h),(out,h))
            with self.assertRaises(Blocked):b2.arrive("early","transfer",depart+timedelta(minutes=14),evidence="synthetic")
            out,h=b2.arrive("arrival","transfer",depart+timedelta(minutes=15),evidence="synthetic")
            self.assertIn(["bithumb","USDT","8"],out["balances"]);self.assertEqual(b2.replay(h),(out,h))
if __name__=="__main__":unittest.main()
