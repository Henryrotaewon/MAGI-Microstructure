import json, tempfile, unittest, urllib.error
from pathlib import Path
from unittest.mock import patch
import autonomous as a
from test_forward import obs
from forward import MIN_START

def tick(t=MIN_START+120,price=100,source="okx"):
    o=obs(t,price)
    o.update(source=source,meta_t=t-1,meta=dict(unit=.01,lot=1,minimum=1,tiers=[
        dict(min=0,max=1000,lever=75,imr=1/75,mmr=.004)]))
    return o

class RuntimeTests(unittest.TestCase):
    def entry(self,r,side=1):
        with patch("forward.signal",return_value=side):
            a.update(r,tick(source=r["source"]))
            self.assertIsNone(r["pos"])
            a.update(r,tick(MIN_START+150,source=r["source"]))
    def test_long_short_leverage_margin_and_reconcile(self):
        for side in (1,-1):
            r=a.new("okx","trend",8)
            self.entry(r,side)
            p=r["pos"];self.assertIsNotNone(p)
            self.assertAlmostEqual(p["margin"]*8,p["qty"]*p["price"])
            self.assertLessEqual(p["qty"]*p["price"],250)
            a.update(r,tick(MIN_START+180,100+side*3))
            self.assertEqual(r["closed"],1)
            self.assertAlmostEqual(r["cash"]-a.INITIAL,r["realized"])
            self.assertGreater(r["realized"],0)
    def test_max_leverage_rejected_when_stop_unsafe(self):
        r=a.new("okx","trend",75)
        self.entry(r)
        self.assertIsNone(r["pos"])
        self.assertIn("maintenance",r["blocked"])
    def test_tier_size_reject(self):
        r=a.new("okx","trend",20)
        with patch("forward.signal",return_value=1):
            a.update(r,tick())
            o=tick(MIN_START+150)
            o["meta"]["tiers"][0]["lever"]=10
            a.update(r,o)
        self.assertIsNone(r["pos"])
        self.assertIn("tier",r["blocked"])
    def test_reject_wrong_source_and_stale(self):
        r=a.new("okx","trend",1)
        with self.assertRaises(ValueError): a.update(r,tick(source="binance"))
        o=tick();o["book_t"]-=6
        with self.assertRaises(ValueError): a.update(r,o)
        self.assertEqual(r["total"],0)
    def test_open_gap_and_funding_change_invalidate(self):
        for typ in ("gap","funding"):
            r=a.new("okx","trend",8);self.entry(r)
            o=tick(MIN_START+300 if typ=="gap" else MIN_START+180)
            if typ=="funding": o["next_funding"]+=1
            a.update(r,o)
            self.assertIn(typ,r["invalid"]);self.assertEqual(r["closed"],0)
    def test_flat_gap_cancels_stale_signal(self):
        r=a.new("okx","trend",8)
        with patch("forward.signal",return_value=1):
            a.update(r,tick());a.update(r,tick(MIN_START+300))
        self.assertIsNone(r["pos"]);self.assertEqual(r["gaps"],1)
    def test_persist_no_contest_state_and_score_block(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"shadow.json"; original=Path(d)/"aurora_state.json";original.write_text("unchanged")
            b=a.Books(p);b.sample("okx",tick());b.save()
            c=a.Books(p)
            self.assertEqual(b.state,c.state)
            self.assertEqual(original.read_text(),"unchanged")
            self.assertTrue(all(not x["score_eligible"] for x in c.report()["books"]))
    def test_binance_direct_no_unverified_high_leverage(self):
        r=a.new("binance","trend",8);self.entry(r)
        self.assertIsNone(r["pos"]);self.assertIn("bracket",r["blocked"])
    def test_access_denied_backoff_is_source_specific_and_persistent(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"state.json";b=a.Books(p)
            with patch("autonomous.time.time",return_value=100):
                b.failure("okx",urllib.error.HTTPError("https://www.okx.com/api/v5/public/instruments",403,"Forbidden",{},None))
            b.save();c=a.Books(p)
            self.assertFalse(c.can_poll("okx",101))
            self.assertTrue(c.can_poll("binance",101))
            self.assertTrue(c.can_poll("okx",3700))
            self.assertEqual(c.state["health"]["okx"]["http_status"],403)
    def test_public_client_identifies_itself(self):
        from io import BytesIO
        with patch("autonomous.urllib.request.urlopen",return_value=BytesIO(b'{"code":"0","data":[{"instId":"BTC-USDT-SWAP"}]}')) as get:
            self.assertEqual(a.okx_get("public/instruments")[0]["instId"],a.SYMBOL)
        req=get.call_args.args[0]
        self.assertEqual(req.get_header("User-agent"),a.OKX_CLIENT)
        self.assertEqual(req.get_header("Accept"),"application/json")
        self.assertEqual(req.full_url,"https://www.okx.com/api/v5/public/instruments")
    def test_one_corrected_client_probe_preserves_backoff(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"state.json";b=a.Books(p)
            b.state["health"]["okx"]={"ok":False,"http_status":403,"retry_after":3700}
            b.save();c=a.Books(p)
            self.assertTrue(c.can_poll("okx",101))
            with patch("autonomous.time.time",return_value=101):
                c.failure("okx",urllib.error.HTTPError("https://www.okx.com/api/v5/public/instruments",403,"Forbidden",{},None))
            c.save();z=a.Books(p)
            self.assertFalse(z.can_poll("okx",102))
            self.assertEqual(z.state["health"]["okx"]["client"],a.OKX_CLIENT)
    def test_okx_quantity_conversion(self):
        inst=dict(instId=a.SYMBOL,ctType="linear",settleCcy="USDT",ctValCcy="BTC",state="live",
                  ctVal=".01",ctMult="1",lotSz="1",minSz="1")
        tr=dict(instFamily="BTC-USDT",minSz="0",maxSz="1000",maxLever="75",imr=".0133333",mmr=".004")
        now=MIN_START+120
        def get(path):
            if "instruments" in path:return [inst]
            if "position-tiers" in path:return [tr]
            if "candles" in path:return [[str(int(t*1000)),"0","0","0",str(p),"0","0","0","1"] for t,p in obs(now)["closes"]]
            if "books" in path:return [dict(ts=str(int((now-1)*1000)),bids=[["99.99","100","0","1"]],asks=[["100.01","100","0","1"]])]
            if "mark-price" in path:return [dict(instId=a.SYMBOL,ts=str(int((now-1)*1000)),markPx="100")]
            return [dict(instId=a.SYMBOL,fundingTime=str(int((now+10000)*1000)),fundingRate=".0001")]
        with patch("autonomous.okx_get",side_effect=get),patch("autonomous.time.time",return_value=now):
            o=a.OKX().collect();a.check(o,"okx")
        self.assertEqual(o["bids"][0][1],1.0)
        self.assertEqual(a.tier_for(o,1)["lever"],75)

if __name__=="__main__": unittest.main()
