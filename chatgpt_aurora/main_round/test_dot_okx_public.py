import unittest,json
from datetime import datetime,timezone,timedelta
from decimal import Decimal as D
from dot_public_capture import Capture,url_for,Archive
from dot_okx_public import instrument,book,mark,funding,tiers
from preflight import Blocked,Depth
from tempfile import TemporaryDirectory

T=datetime(2026,12,29,8,0,3,tzinfo=timezone.utc)
M="BTC-USDT-SWAP"
TS=str(int((T-timedelta(seconds=1)).timestamp()*1000))

def cap(kind,data,status=200,received=T):
    raw=json.dumps(dict(code="0",data=data)).encode()
    return Capture("okx",kind,M,url_for("okx",kind,M),received-timedelta(seconds=1),received,status,raw,
                   "" if status==200 else "HTTP "+str(status))
def meta(**kw):
    return dict(instId=M,instType="SWAP",state="live",ctType="linear",ctValCcy="BTC",
                settleCcy="USDT",ctMult="1",ctVal="0.01",lotSz="0.01",minSz="0.01",tickSz="0.1")|kw
def books(**kw):
    return dict(ts=TS,bids=[["48000.0","10","0","1"]],asks=[["48000.1","12","0","1"]])|kw
def fund(**kw):
    return dict(instId=M,instType="SWAP",fundingTime=TS,realizedRate="-0.0001",fundingRate="0.001")|kw

class TestOKX(unittest.TestCase):
    def test_url_scope(self):
        for k in ("instrument","swap_book","mark","funding_history","tiers"):
            self.assertTrue(url_for("okx",k,M).startswith("https://www.okx.com/api/v5/"))
        for k in ("orders","book","fx"):
            with self.assertRaises(Blocked):url_for("okx",k,M)
        with self.assertRaises(Blocked):url_for("okx","instrument","BTC-USD-SWAP")
    def test_contract_floor(self):
        ct=instrument(cap("instrument",[meta()]),M,T)
        self.assertEqual(ct.floor("0.01009"),D("1"))
        with self.assertRaises(Blocked):ct.floor("0.00001")
    def test_bad_instrument(self):
        for params in (dict(ctType="inverse"),dict(ctValCcy="USD"),dict(state="suspend"),dict(ctMult="10"),
                       dict(minSz="0.015"),dict(settleCcy="BTC"),dict(instId="ETH-USDT-SWAP")):
            with self.assertRaises(Blocked):instrument(cap("instrument",[meta(**params)]),M,T)
    def test_snapshot_and_depth(self):
        ct=instrument(cap("instrument",[meta()]),M,T)
        q=book(cap("swap_book",[books()]),ct,T-timedelta(seconds=2),T)
        self.assertEqual(q.asks[0],(D("48000.1"),D("0.12")))
        d=Depth(); p=d.plan(q,"buy",D("0.01"),T,T-timedelta(seconds=2)); d.commit(p)
        with self.assertRaises(Blocked):d.plan(q,"buy",D("0.003"),T,T-timedelta(seconds=2))
    def test_book_bad(self):
        ct=instrument(cap("instrument",[meta()]),M,T)
        for x in (books(ts=str(int((T-timedelta(seconds=6)).timestamp()*1000))),
                  books(asks=[["47999","12","0","1"]]),books(asks=[["48000.12","12","0","1"]]),
                  books(asks=[["48000.1","0.001","0","1"]])):
            with self.assertRaises(Blocked):book(cap("swap_book",[x]),ct,T-timedelta(seconds=2),T)
        with self.assertRaises(Blocked):book(cap("swap_book",[books()]),ct,T,T)
    def test_mark(self):
        row=dict(instType="SWAP",instId=M,markPx="48000",ts=TS)
        self.assertEqual(mark(cap("mark",[row]),M,T)[0],D("48000"))
        with self.assertRaises(Blocked):mark(cap("mark",[row|dict(instId="ETH-USDT-SWAP")]),M,T)
    def test_funding_realized(self):
        self.assertEqual(funding(cap("funding_history",[fund()]),M)[0][1],D("-0.0001"))
        for x in (fund(realizedRate=""),fund(instId="ETH-USDT-SWAP"),fund(fundingTime=str(int((T+timedelta(seconds=1)).timestamp()*1000)))):
            with self.assertRaises(Blocked):funding(cap("funding_history",[x]),M)
        with self.assertRaises(Blocked):funding(cap("funding_history",[fund(),fund()]),M)
    def test_tiers(self):
        ct=instrument(cap("instrument",[meta()]),M,T)
        a=dict(instFamily="BTC-USDT",tier="1",minSz="0",maxSz="1000",mmr="0.004",imr="0.01",maxLever="100")
        b=a|dict(tier="2",minSz="1000.01",maxSz="2000",mmr="0.01",imr="0.02",maxLever="50")
        got=tiers(cap("tiers",[b,a]),M,ct)
        self.assertEqual(got[0]["mmr"],D("0.004"))
        self.assertEqual(got[0]["max_leverage"],D(100))
        self.assertEqual(got[1]["min_contracts"]-got[0]["max_contracts"],ct.lot)
        for bad in (dict(minSz="1000.02"),dict(minSz="999.99"),dict(minSz="1000.001"),dict(maxLever=""),dict(maxLever="150")):
            with self.assertRaises(Blocked):tiers(cap("tiers",[a,b|bad]),M,ct)
    def test_public_client_identifies_itself(self):
        from unittest.mock import patch,MagicMock
        from dot_public_capture import capture_public
        fake=MagicMock()
        fake.open.return_value.__enter__.return_value.status=200
        fake.open.return_value.__enter__.return_value.read.return_value=b'{"code":"0","data":[{}]}'
        with TemporaryDirectory() as root,patch("dot_public_capture.build_opener",return_value=fake):
            capture_public(Archive(root),"okx","instrument",M)
        req=fake.open.call_args.args[0]
        self.assertEqual(req.get_header("User-agent"),"MAGI-AURORA-PublicDataProbe/1.0")
        self.assertEqual(req.get_method(),"GET")
    def test_http_failure_and_envelope(self):
        x=cap("instrument",[],status=403)
        with TemporaryDirectory() as root:
            a=Archive(root)
            ref=a.save(x)
            self.assertEqual(a.read(ref),x)
            with self.assertRaises(Blocked):instrument(a.read(ref),M,T)
if __name__=="__main__":unittest.main()
