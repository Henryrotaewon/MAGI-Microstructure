import unittest,json
from datetime import timedelta
from tempfile import TemporaryDirectory
from preflight import D,Blocked
from dot_public_capture import Capture,Archive,url_for
from dot_adaptive_okx_research import AdaptiveResearch
from test_dot_binance_derivative_ledger import funded

class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.b,_,self.t=funded();self.a=Archive(self.tmp.name);self.r=AdaptiveResearch(self.b,self.a)
        self.m1="BICO-USDT-SWAP";self.m2="RIVER-USDT-SWAP"
    def cap(self,m,k,data,at):
        return self.a.save(Capture("okx",k,m,url_for("okx",k,m),at-timedelta(milliseconds=200),at,200,json.dumps(dict(code="0",data=data)).encode()))
    def ms(self,t):return str(int(t.timestamp()*1000))
    def admit(self,m,at,fee=".0005"):
        b=m.split("-")[0];face="1" if b=="BICO" else ".1"
        i=self.cap(m,"instrument",[dict(instId=m,instType="SWAP",state="live",ctType="linear",ctValCcy=b,settleCcy="USDT",ctMult="1",ctVal=face,lotSz="1",minSz="1",tickSz="0.0001")],at)
        t=self.cap(m,"tiers",[dict(instFamily=b+"-USDT",tier="1",minSz="0",maxSz="1000000",mmr=".02",imr=".1",maxLever="10")],at)
        return self.r.admit(m,i,t,at,normal_fee=fee)
    def args(self,m,at,px="0.01"):
        p=D(px);mark=self.cap(m,"mark",[dict(instId=m,instType="SWAP",markPx=str(p),ts=self.ms(at-timedelta(milliseconds=100)))],at)
        q=self.cap(m,"swap_book",[dict(ts=self.ms(at-timedelta(milliseconds=100)),asks=[[str(p+D(".0001")),"1000000","0","1"]],bids=[[str(p), "1000000","0","1"]])],at)
        a=at.replace(second=0,microsecond=0)+timedelta(minutes=1)
        schedule=self.cap(m,"funding_schedule",[dict(instId=m,instType="SWAP",fundingTime=self.ms(a),nextFundingTime=self.ms(a+timedelta(hours=1)),ts=self.ms(at))],at)
        return dict(signal=at-timedelta(seconds=1),at=at,book_ref=q,mark_ref=mark,schedule_ref=schedule,side=1,budget_usdt="100",leverage=3,reason="fixture"),a
    def opening(self,m,at,px="0.01"):
        self.admit(m,at);args,due=self.args(m,at,px);return self.r.open(m,**args),due
    def closing(self,m,at,px="0.011"):
        a,_=self.args(m,at,px)
        return self.r.reduce(m,signal=a["signal"],at=at,book_ref=a["book_ref"],mark_ref=a["mark_ref"],reason="fixture exit")
    def test_rotate_dynamic_markets_shared_wallet(self):
        x,_=self.opening(self.m1,self.t);self.assertEqual(x["face"],D(1))
        t=self.t+timedelta(seconds=3);self.admit(self.m2,t);a,_=self.args(self.m2,t,"1.12")
        with self.assertRaisesRegex(Blocked,"other risk"):self.r.open(self.m2,**a)
        self.closing(self.m1,t);t+=timedelta(seconds=2)
        x,_=self.opening(self.m2,t,"1.12");self.assertEqual(x["face"],D(".1"));self.assertEqual(x["contract"],self.m2)
        self.assertEqual(self.r.e[self.m1].history[-1][2],-self.r.e[self.m1].history[0][2])
    def test_cross_market_quote_and_fees_blocked(self):
        with self.assertRaisesRegex(Blocked,"fee"):self.admit(self.m1,self.t,".00075")
        self.admit(self.m1,self.t);a,_=self.args(self.m2,self.t,"1.12")
        with self.assertRaises(Blocked):self.r.open(self.m1,**a)
    def test_closed_market_funding_retained_and_other_market_blocked(self):
        x,due=self.opening(self.m1,self.t)
        at=due+timedelta(seconds=2);self.closing(self.m1,at)
        self.admit(self.m2,at);a,_=self.args(self.m2,at,"1")
        with self.assertRaisesRegex(Blocked,"funding unresolved"):self.r.open(self.m2,**a)
        later=due+timedelta(minutes=1,seconds=2)
        h=self.cap(self.m1,"funding_history",[dict(instId=self.m1,instType="SWAP",fundingTime=self.ms(due),realizedRate="-.001")],later)
        c=self.cap(self.m1,"settle_mark_"+self.ms(due),[[self.ms(due),".01",".011",".009",".01","1"]],later)
        out=self.r.settle(self.m1,settled=due,at=later,history_ref=h,settlement_mark_ref=c)
        self.assertEqual(out["amount"],x["qty"]*D(".01")*D(".001"))
        with self.assertRaises(Blocked):self.r.settle(self.m1,settled=due,at=later,history_ref=h,settlement_mark_ref=c)
        a,_=self.args(self.m2,later,"1");self.assertEqual(self.r.open(self.m2,**a)["contract"],self.m2)
