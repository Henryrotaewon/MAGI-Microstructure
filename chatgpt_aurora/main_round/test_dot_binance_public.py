import unittest,json,random
from datetime import datetime,timezone,timedelta
from decimal import Decimal as D
from tempfile import TemporaryDirectory
from pathlib import Path
from dot_public_capture import Capture,Archive,url_for,MAX_BYTES
from dot_binance_public import instrument,book,mark,funding
from preflight import Blocked,Depth
T=datetime(2026,12,29,9,0,3,tzinfo=timezone.utc); M="BTCUSDT"
TS=int((T-timedelta(seconds=1)).timestamp()*1000)
def cap(k,x,status=200):
    return Capture("binance",k,M,url_for("binance",k,M),T-timedelta(seconds=1),T,status,
        json.dumps(x).encode(),"" if status==200 else "HTTP "+str(status))
def meta(**kw):
    return {"symbols":[dict(symbol=M,baseAsset="BTC",quoteAsset="USDT",marginAsset="USDT",status="TRADING",
        contractType="PERPETUAL",liquidationFee="0.0125",filters=[
          dict(filterType="PRICE_FILTER",tickSize="0.10"),dict(filterType="LOT_SIZE",stepSize="0.001"),
          dict(filterType="MARKET_LOT_SIZE",stepSize="0.001",minQty="0.001",maxQty="120"),
          dict(filterType="MIN_NOTIONAL",notional="50")])|kw]}
def orderbook(**kw):
    return dict(lastUpdateId=123,E=TS,T=TS,bids=[["48650.0","4.101"]],asks=[["48650.1","8.424"]])|kw
def event(**kw):
    return dict(symbol=M,fundingTime=TS,fundingRate="0.00003271",markPrice="48492.46300725")|kw
class TestBinance(unittest.TestCase):
    def test_allowed_routes(self):
        for k in ("instrument","swap_book","mark","funding_history"):
            self.assertTrue(url_for("binance",k,M).startswith("https://fapi.binance.com/fapi/v1/"))
        for k in ("tiers","orders","book","fx"):
            with self.assertRaises(Blocked):url_for("binance",k,M)
    def test_quantity_filters(self):
        ct=instrument(cap("instrument",meta()),M,T)
        self.assertEqual(ct.quantity("0.0029","48650"),D("0.002"))
        self.assertEqual(ct.liquidation_fee,D("0.0125"))
        for q in ("0.001","120.001"):
            with self.assertRaises(Blocked):ct.quantity(q,"48650")
    def test_product_identity(self):
        for x in (meta(status="BREAK"),meta(contractType="CURRENT_QUARTER"),meta(marginAsset="BTC"),meta(filters=[])):
            with self.assertRaises(Blocked):instrument(cap("instrument",x),M,T)
        with self.assertRaises(Blocked):instrument(cap("instrument",meta(),403),M,T)
    def test_book_base_units_depth(self):
        ct=instrument(cap("instrument",meta()),M,T)
        q=book(cap("swap_book",orderbook()),ct,T-timedelta(seconds=2),T)
        self.assertEqual(q.bids[0],(D("48650"),D("4.101")))
        d=Depth();d.commit(d.plan(q,"sell",D("0.400"),T,T-timedelta(seconds=2)))
        with self.assertRaises(Blocked):d.plan(q,"sell",D("0.011"),T,T-timedelta(seconds=2))
    def test_book_rejection(self):
        ct=instrument(cap("instrument",meta()),M,T)
        for x in (orderbook(E=TS-6000,T=TS-6000),orderbook(E=TS-1),orderbook(lastUpdateId=0),
                  orderbook(asks=[["48650.01","8.424"]]),orderbook(bids=[["48650.0","4.1011"]])):
            with self.assertRaises(Blocked):book(cap("swap_book",x),ct,T-timedelta(seconds=2),T)
        with self.assertRaises(Blocked):book(cap("swap_book",orderbook()),ct,T,T)
    def test_mark(self):
        self.assertEqual(mark(cap("mark",dict(symbol=M,markPrice="48652.4",time=TS)),M,T)[0],D("48652.4"))
        with self.assertRaises(Blocked):mark(cap("mark",dict(symbol=M,markPrice="1",time=TS-6000)),M,T)
    def test_settled_history_mark_required(self):
        self.assertEqual(funding(cap("funding_history",[event()]),M)[0][1],(D("0.00003271"),D("48492.46300725")))
        for x in (event(markPrice=""),event(fundingTime=TS+6000),event(symbol="ETHUSDT")):
            with self.assertRaises(Blocked):funding(cap("funding_history",[x]),M)
        with self.assertRaises(Blocked):funding(cap("funding_history",[event(),event()]),M)
    def test_large_archive_roundtrip_and_tamper(self):
        raw=b"x"*MAX_BYTES+random.Random(7).randbytes(65000)
        c=Capture("binance","instrument",M,url_for("binance","instrument",M),T,T,200,raw)
        with TemporaryDirectory() as root:
            a=Archive(root);r=a.save(c);self.assertEqual(a.read(r),c);self.assertEqual(a.save(c),r)
            parts=sorted(next(Path(root).glob("*.parts")).iterdir())
            self.assertGreater(len(parts),1)
            p=parts[0];p.write_bytes(b"y"+p.read_bytes()[1:])
            with self.assertRaises(Blocked):a.read(r)
    def test_other_endpoints_still_bounded(self):
        c=Capture("binance","mark",M,url_for("binance","mark",M),T,T,200,b"x"*(MAX_BYTES+1))
        with self.assertRaises(Blocked):c.encode()
if __name__=="__main__":unittest.main()
