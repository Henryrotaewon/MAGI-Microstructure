from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import unittest,json
from preflight import Blocked,SEED_KRW
from dot_strategy_replay import (MARKETS,HOUR,WINDOW,WARMUP,signal,replay,parse,PRICE_IMPACT,FEE_EXTRA)

T=datetime(2026,12,1,tzinfo=timezone.utc)
def candles(flat=False):
    times=[T+i*HOUR for i in range(400)]
    series={}
    for m in MARKETS:
        series[m]=[(t,p,p,p,p,D(100)) for i,t in enumerate(times) for p in [D(100) if flat else D(100)+D(i)/2]]
    return times,series

class TestStrategyReplay(unittest.TestCase):
    def test_cash_flat(self):
        times,s=candles()
        r=replay(times,s,48,48+WINDOW,"cash")
        self.assertEqual(r["nav"],SEED_KRW);self.assertEqual(r["closed"],0);self.assertFalse(r["official_score"])
    def test_hold_cost_on_flat_price(self):
        times,s=candles(flat=True)
        r=replay(times,s,48,48+WINDOW,"btc_hold")
        expected=D(4000000)+D(1000000)/(D(100)*(1+PRICE_IMPACT)*(1+FEE_EXTRA))*D(100)*(1-PRICE_IMPACT)*(1-FEE_EXTRA)
        self.assertEqual(r["nav"],expected);self.assertEqual(r["closed"],1);self.assertLess(r["return_pct"],0)
    def test_stress_impact_costs_more(self):
        times,s=candles(flat=True)
        self.assertLess(replay(times,s,48,216,"btc_hold",D(".002"))["nav"],replay(times,s,48,216,"btc_hold")["nav"])
    def test_completed_history_only(self):
        times,s=candles()
        h={m:s[m][:48] for m in MARKETS}
        self.assertEqual(signal("trend",h)[0],"entry")
        for m in MARKETS:
            s[m][48]=(times[48],D(1),D(1),D(1),D(1),D(100))
        self.assertEqual(signal("trend",{m:s[m][:48] for m in MARKETS}),signal("trend",h))
    def test_no_risk_on_flat_trend(self):
        times,s=candles(flat=True)
        self.assertEqual(signal("trend",{m:s[m][:48] for m in MARKETS}),("hold",None))
    def test_no_incomplete_candle(self):
        row=dict(market="KRW-BTC",candle_date_time_utc=T.replace(tzinfo=None).isoformat(),
                 timestamp=int((T+timedelta(minutes=59)).timestamp()*1000),opening_price=100,high_price=101,low_price=99,trade_price=100,candle_acc_trade_volume=1)
        raw=json.dumps([row]).encode()
        with self.assertRaises(Blocked):parse(raw,"KRW-BTC",T+timedelta(minutes=59))
        self.assertEqual(len(parse(raw,"KRW-BTC",T+HOUR)),1)
        with self.assertRaises(Blocked):parse(raw,"KRW-ETH",T+HOUR)
    def test_one_hour_lag_prevents_late_storage_peek(self):
        times,s=candles()
        r=replay(times,s,48,216,"trend")
        for m in MARKETS:
            s[m][47]=(times[47],D(1),D(1),D(1),D(1),D(100))
        changed=replay(times,s,48,216,"trend")
        self.assertEqual(r["trades"][0],changed["trades"][0])
    def test_research_storage_delay_only(self):
        row=dict(market="KRW-BTC",candle_date_time_utc=T.replace(tzinfo=None).isoformat(),
                 timestamp=int((T+HOUR+timedelta(milliseconds=48)).timestamp()*1000),
                 opening_price=100,high_price=101,low_price=99,trade_price=100,candle_acc_trade_volume=1)
        self.assertEqual(len(parse(json.dumps([row]).encode(),"KRW-BTC",T+HOUR)),1)
        row["timestamp"]+=2000
        with self.assertRaises(Blocked):parse(json.dumps([row]).encode(),"KRW-BTC",T+HOUR)
    def test_wrong_window_blocked(self):
        times,s=candles()
        with self.assertRaises(Blocked):replay(times,s,0,WINDOW,"trend")
if __name__=="__main__":unittest.main()
