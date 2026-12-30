import unittest,json,hashlib
from dot_gate_settlement_probe import assess
def packet(t,typ="mark",event=None):
    d=dict(contract="BTC_USDT",price_type=typ,t_us=t,mark_price="65000")
    if event:d["event_type"]=event
    s=json.dumps(dict(channel="futures.tickers",event="update",result=[d]))
    return dict(raw=s,sha256=hashlib.sha256(s.encode()).hexdigest(),received="2026-12-30T08:00:01+00:00")
class TestSettlementProbe(unittest.TestCase):
    def test_exact_ticker_not_exact_settlement(self):
        x=assess([packet(999999),packet(1000000),packet(1000001),packet(1000000,"last"),packet(1000000,"mark","snapshot")],1)
        self.assertEqual(x["ticker_mark_updates"],3)
        self.assertEqual(x["recent_mark_context_updates"],4)
        self.assertEqual(len(x["exact_timestamp_tickers"]),1)
        self.assertIsNone(x["settlement_mark"]);self.assertIsNone(x["funding_payment"])
    def test_tamper_rejected(self):
        x=packet(1000000);x["raw"]+=" "
        with self.assertRaises(AssertionError):assess([x],1)
