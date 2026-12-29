import base64,json,unittest
from datetime import datetime,timezone
from decimal import Decimal as D
from hashlib import sha256
from preflight import Blocked
import dot_bybit_public_probe as bybit
import dot_gate_public_probe as gate

def record(mod,k,status,raw):
    r=dict(kind=k,url=mod.url(k),docs=mod.DOC if mod is gate else mod.ROUTES[k][2],
        requested="2026-12-29T20:00:00+00:00",received="2026-12-29T20:00:01+00:00",
        status=status,error="" if status==200 else f"HTTP {status}",
        raw_b64=base64.b64encode(raw).decode(),raw_sha256=sha256(raw).hexdigest())
    if mod is gate:r["size_decimal_header"]="1"
    return r

class ProbeTest(unittest.TestCase):
    def test_denied_bybit_remains_unadmitted(self):
        r=record(bybit,"instrument",403,b"blocked")
        out=bybit.evaluate([r]);self.assertFalse(out["venue_admitted"]);self.assertEqual(out["attempted"],{"instrument":403})
        r["raw_sha256"]="0"*64
        with self.assertRaises(Blocked):bybit.evaluate([r])
    def test_gate_tier_arithmetic(self):
        terms=dict(enable_decimal=False,min_size="1",max_size="1000",multiplier=".0001",max_leverage="100")
        tiers=[dict(tier=1,limit="10000",mmr=".005",deduction="0",maxleverage="100"),
               dict(tier=2,limit="50000",mmr=".01",deduction="50",maxleverage="50")]
        o=gate.margin_arithmetic(terms,tiers,contracts="2",entry="50000",mark="50000",
                                 leverage="10",side=1,margin="1",accrued_funding="0",liquidation_fee=".00075")
        self.assertEqual(o["notional"],D(10));self.assertEqual(o["required_maintenance"],D(".05"))
        self.assertEqual(o["close_reserve"],D(".0075"));self.assertFalse(o["liquidation_trigger"])
        low=gate.margin_arithmetic(terms,tiers,contracts="2",entry="50000",mark="45000",
                                  leverage="10",side=1,margin="1",accrued_funding="0",liquidation_fee=".00075")
        self.assertTrue(low["liquidation_trigger"]);self.assertFalse(low["score_eligible"])
        with self.assertRaises(Blocked):gate.margin_arithmetic(terms,tiers,contracts="2.5",entry="50000",mark="50000",
                              leverage="10",side=1,margin="1",accrued_funding="0",liquidation_fee=".00075")
    def test_actual_conflict_remains_unadmitted(self):
        # Synthetic minimal official-format response; raw product fee deliberately differs from VIP table.
        contract=dict(name="BTC_USDT",type="direct",status="trading",in_delisting=False,
              quanto_multiplier="0.0001",order_size_min="1",order_size_max="1000",
              enable_decimal=False,order_price_round="0.1",leverage_max="100",taker_fee_rate=".00075",
              funding_interval=28800,mark_price="50000")
        risk=[dict(tier=1,risk_limit="100000",initial_rate=".01",maintenance_rate=".005",leverage_max="100",deduction="0")]
        us=int(datetime(2026,12,29,20,tzinfo=timezone.utc).timestamp()*1_000_000)+500000
        book=dict(bids=[dict(p="49999",s="100")],asks=[dict(p="50000",s="100")],update_us=us)
        funding=[dict(r="0.00001",t=us//1000000-3600)]
        records=[record(gate,k,200,json.dumps(v).encode()) for k,v in dict(contract=contract,risk=risk,book=book,funding=funding).items()]
        out=gate.evaluate(records);self.assertTrue(out["fee_conflict"]);self.assertFalse(out["venue_admitted"])
if __name__=="__main__":unittest.main()
