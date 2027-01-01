import gzip,base64,json,threading,unittest
from datetime import timedelta,timezone
from hashlib import sha256
from preflight import D,Blocked
from readiness_v2 import canonical
from durable_spot import timestamp
from dot_public_capture import Capture,url_for,FX_MARKET
from dot_forward_probe import save_blob
from dot_okx_exception_portfolio import OKXPortfolio,copy_okx_prefix
from dot_portfolio_checkpoint import pack,restore
from dot_active_pilot_signal import ID,M,MARKETS,STEP,url,signal_id,cutoff_of,direction
from dot_active_pilot_supervisor import ActivePilotSupervisor
from dot_active_pilot_policy import validate_pilot
from test_dot_okx_public import meta,books
import test_dot_portfolio_migration as fixtures

class ActivePilotTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.MigrationTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.t=self.f.t;self.w=self.f.w;self.base=self.f.base
        self.clock_at=self.t+timedelta(seconds=10);self.lock=threading.Lock()
        ev=dict(src="upbit",dest="binance",asset="USDT",network="TRC20",withdrawal_enabled=True,deposit_enabled=True,
            withdrawal_ref="https://example.test/withdraw",deposit_ref="https://example.test/deposit",fee_ref="https://example.test/fee",checked_at=self.t.isoformat(),minimum_withdrawal="5",minimum_deposit="1",
            official_withdrawal_fee=dict(official=True,venue="upbit",asset="USDT",network="TRC20",url="https://example.test/fee",checked_at=self.t.isoformat(),fixed="0",rate="0"))
        self.appr=dict(strategy_id=ID,approved=True,mode="PAPER_ONLY",approval_ref="https://example.test/fixture",review_commit="d"*40,route_evidence=ev)
        self.root=self.base/"aurora-portfolio-shadow-r1";copy_okx_prefix(self.f.old.journal.path.parent,self.root,self.w,self.f.head)
        m=self.root/"migration_anchor.json";x=json.loads(m.read_text());x["host_activation"]=dict(effective_at=self.t.isoformat(),pilot=self.appr);m.write_text(canonical(x))
        self.r=OKXPortfolio(self.root,self.w,fixture_mode=True)
        _,h=self.r.submit("attach","portfolio_attach",dict(source_head=self.f.head,mode="PAPER_CANDIDATE_ONLY"),self.clock(),expected=self.f.head)
        self.prices={"KRW-USDT":D(1353),"KRW-ETH":D(5000000),"KRW-SOL":D(150000),"KRW-BTC":D(65000000)}
        self.mark=D(48000);self.depth=D(1000);self.spot_depth=D(50000);self.moves=[".02",".02",".02"]
        self.sup=self.new_supervisor(self.r)
    def clock(self):return self.clock_at
    def advance(self,seconds):self.clock_at+=timedelta(seconds=seconds)
    def fresh_time(self):
        with self.lock:
            self.advance(.05);sent=self.clock();self.advance(.05);got=self.clock()
        return sent,got
    def capture(self,archive,venue,kind,market,**kw):
        sent,got=self.fresh_time();ms=int(got.timestamp()*1000)
        if venue=="upbit":
            if kind=="book":
                price=self.prices[market];raw=[dict(market=market,timestamp=ms,orderbook_units=[dict(bid_price=str(price-D(1)),ask_price=str(price),bid_size=str(self.spot_depth),ask_size=str(self.spot_depth))])]
            else:
                minute=got.replace(second=0,microsecond=0)-timedelta(minutes=1)
                raw=[dict(market=market,candle_date_time_utc=minute.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),trade_price="1350",timestamp=int((minute+timedelta(seconds=59)).timestamp()*1000))]
        else:
            if kind=="instrument":v=[meta()]
            elif kind=="tiers":v=[dict(instFamily="BTC-USDT",tier="1",minSz="0",maxSz="1000",mmr="0.004",imr="0.01",maxLever="100")]
            elif kind=="funding_schedule":
                due=got.replace(minute=0,second=0,microsecond=0)+timedelta(hours=4)
                v=[dict(instId=M,instType="SWAP",ts=str(ms),fundingTime=str(int(due.timestamp()*1000)),nextFundingTime=str(int((due+timedelta(hours=8)).timestamp()*1000)))]
            elif kind=="mark":v=[dict(instId=M,instType="SWAP",markPx=str(self.mark),ts=str(ms))]
            elif kind=="swap_book":
                v=[books(ts=str(ms),bids=[[str(self.mark-D(".1")),str(self.depth),"0","1"]],asks=[[str(self.mark+D(".1")),str(self.depth),"0","1"]])]
            else:raise AssertionError(kind)
            raw=dict(code="0",data=v)
        return archive.save(Capture(venue,kind,market,url_for(venue,kind,market),sent,got,200,json.dumps(raw).encode()))
    def signal_capture(self,root,cutoff):
        root.mkdir(parents=True,exist_ok=True);refs={}
        for m,mv in zip(MARKETS,self.moves):
            sent,got=self.fresh_time();raw=[]
            for i in range(33):
                t=cutoff-STEP*(33-i);price=D(100)*(1+D(mv)*D(max(0,i-15))/D(16))
                raw.append(dict(market=m,candle_date_time_utc=t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                    timestamp=int((t+STEP-timedelta(seconds=1)).timestamp()*1000),opening_price=str(price),high_price=str(price),low_price=str(price),trade_price=str(price)))
            b=json.dumps(raw).encode()
            refs[m]=save_blob(root,dict(market=m,url=url(m,cutoff),status=200,requested=sent,received=got,raw_sha256=sha256(b).hexdigest(),body=base64.b64encode(gzip.compress(b,mtime=0)).decode()))
        return refs
    def new_supervisor(self,r):
        return ActivePilotSupervisor(r,clock=self.clock,capture=self.capture,signal_capture=self.signal_capture,remote_entry_guard=lambda:True)
    def settle(self):
        for _ in range(12):
            d=self.r.status(self.clock())
            if not d["obligations"] and not d["state"]["pending_fx"]:return
            if d["obligations"]:self.sup.slot_step()
            elif d["state"]["pending_fx"]:self.sup.fx_step()
        self.fail("fixture FX/valuation did not finish")
    def funded(self):
        out=self.sup.pilot_step();self.assertIn("gross_krw",out);self.assertLessEqual(D(out["gross_krw"])+D(out["cost_krw"]),D(1500000))
        self.settle();self.advance(20)
        out=self.sup.pilot_step();self.assertIn("transfer",out);self.settle()
        d=self.r.status(self.clock());arr=timestamp(d["state"]["pilot"]["transfer"]["arrival"])
        self.clock_at=arr-timedelta(seconds=1)
        self.assertEqual(self.sup.pilot_step(),"15-minute collateral lock")
        self.assertFalse(self.r.status(self.clock())["state"]["pilot"]["arrival"])
        self.clock_at=arr+timedelta(seconds=1)
        self.sup.pilot_step();self.assertTrue(self.r.status(self.clock())["state"]["pilot"]["arrival"])
    def open(self,moves,product):
        self.moves=moves;self.funded()
        out=self.sup.pilot_step();self.assertEqual(out["product"],product)
        self.sup.pilot_step()
        return self.r.status(self.clock())
    def test_long_full_pipeline_and_partial_stop_latched(self):
        d=self.open([".02",".02",".02"],"linear");p=d["state"]["derivative"]["position"]
        self.assertEqual(p["side"],1);self.assertEqual(D(p["lev"]),2);self.assertLessEqual(D(p["qty"])*D(p["entry"])*D(1350),D(3000000))
        self.settle();self.mark=D(47000);self.depth=D(1)
        x=self.sup.risk_step();self.assertGreater(D(x["fill"]["remaining_contracts"]),0)
        self.assertTrue(self.r.status(self.clock())["state"]["pilot"]["exit_pending"])
        self.depth=D(1000);self.settle();self.mark=D(48000)
        self.sup.risk_step();self.assertIsNone(self.r.status(self.clock())["state"]["derivative"]["position"])
        self.settle();self.assertTrue(self.r.status(self.clock())["state"]["pilot"]["last_exit"])
        q=self.r.replay();cp=self.base/"portfolio-checkpoint-shadow-active";pack(self.r,cp,q["head"])
        dest=self.base/"restore"/self.root.name;dest.parent.mkdir();r2,x=restore(cp,dest,self.w,q["head"],fixture_mode=True)
        self.assertEqual(x,q);self.assertTrue(r2.pilot_enabled);self.assertEqual(r2.status(self.clock())["state"]["pilot"],q["state"]["pilot"])
        self.assertTrue((dest/"pilot_candles").is_dir())
    def test_short_full_pipeline_take_profit(self):
        d=self.open(["-.02","-.02","-.02"],"linear");p=d["state"]["derivative"]["position"]
        self.assertEqual(p["side"],-1);self.settle();self.mark=D(47000)
        x=self.sup.risk_step();self.assertEqual(D(x["fill"]["remaining_contracts"]),0)
        self.settle();self.assertIsNone(self.r.status(self.clock())["state"]["derivative"]["position"])
    def test_relative_leader_spot_entry_exit_and_strategy_verifier(self):
        d=self.open([".02",".04",".021"],"spot");p=d["state"]["pilot"]["spot_pos"]
        self.assertEqual(p["market"],"KRW-ETH");self.assertIsNone(d["state"]["derivative"]["position"])
        self.settle();self.prices["KRW-ETH"]=D(4850000);self.sup.risk_step();self.settle()
        self.assertIsNone(self.r.status(self.clock())["state"]["pilot"]["spot_pos"])
        from dot_portfolio_spot_bridge import PortfolioSpotStrategy
        self.assertGreaterEqual(PortfolioSpotStrategy(self.r).verify_intents(self.r.replay()["head"])["fills"],2)
    def test_spot_partial_stop_continues_after_recovery(self):
        d=self.open([".02",".04",".02"],"spot");qty=D(d["state"]["pilot"]["spot_pos"]["qty"]);self.settle()
        self.prices["KRW-ETH"]=D(4850000);self.spot_depth=D(1)
        self.sup.risk_step();left=self.r.status(self.clock())["state"]["pilot"]["spot_pos"]
        self.assertGreater(D(left["qty"]),0);self.assertLess(D(left["qty"]),qty);self.assertEqual(left["exit_pending"],"pilot-spot-exit:stop")
        self.spot_depth=D(50000);self.settle();self.prices["KRW-ETH"]=D(5000000)
        self.sup.risk_step();self.settle();self.assertIsNone(self.r.status(self.clock())["state"]["pilot"]["spot_pos"])
    def test_hold_after_funding_and_duplicate_funding_block(self):
        self.moves=[".001",".001",".001"];self.funded()
        out=self.sup.pilot_step();self.assertEqual(out["side"],0);self.assertEqual(self.sup.pilot_step(),"no aligned directional signal")
        self.assertIsNone(self.r.status(self.clock())["state"]["derivative"]["position"])
        self.assertEqual(len([x for x in self.r.j.replay() if x["body"]["payload"]["command"]=="portfolio_buy_usdt"]),1)
    def test_restart_during_transfer_no_second_allocation(self):
        self.sup.pilot_step();self.settle();self.advance(20);self.sup.pilot_step();self.settle()
        d=self.r.status(self.clock());arr=timestamp(d["state"]["pilot"]["transfer"]["arrival"])
        cp=self.base/"portfolio-checkpoint-shadow-lock";pack(self.r,cp,d["head"])
        dest=self.base/"new"/self.root.name;dest.parent.mkdir();q,x=restore(cp,dest,self.w,d["head"],fixture_mode=True)
        self.r=q;self.sup=self.new_supervisor(q);self.clock_at=arr-timedelta(seconds=1)
        self.assertEqual(self.sup.pilot_step(),"15-minute collateral lock")
        self.clock_at=arr+timedelta(seconds=1);self.sup.pilot_step()
        cmds=[z["body"]["payload"]["command"] for z in q.j.replay()]
        self.assertEqual((cmds.count("portfolio_buy_usdt"),cmds.count("portfolio_transfer"),cmds.count("portfolio_arrival")),(1,1,1))
    def test_signal_stale_and_no_remote_entry_fail_closed(self):
        self.sup.remote_entry_guard=lambda:False
        self.assertEqual(self.sup.pilot_step(),"funding prerequisites")
        self.assertIsNone(self.r.status(self.clock())["state"]["pilot"]["buy"])
        self.sup.remote_entry_guard=lambda:True
        self.funded();self.sup.pilot_step()
        cut=cutoff_of(self.clock());self.clock_at=cut+timedelta(seconds=91)
        self.assertEqual(self.sup.pilot_step(),"await next quarter-hour")
        self.assertIsNone(self.r.status(self.clock())["state"]["derivative"]["position"])
    def test_pilot_signal_raw_tampering_blocks_replay(self):
        self.funded();self.sup.pilot_step()
        row=next(z for z in reversed(self.r.j.replay()) if z["body"]["payload"]["command"]=="portfolio_pilot_signal")
        ref=next(iter(row["body"]["payload"]["inputs"]["refs"].values()))
        p=self.root/"pilot_candles"/(ref+".json");p.write_bytes(p.read_bytes()+b" ")
        with self.assertRaisesRegex(Blocked,"altered"):self.r.replay()
    def test_daily_drawdown_and_cooldown_blocks(self):
        from dot_active_pilot_policy import baseline_and_limits,opening_allowed
        def sample(t,nav):return dict(at=t.isoformat(),nav_krw=str(nav),provisional=False,fx="1350")
        self.assertTrue(baseline_and_limits([sample(self.t,5000000)],self.t,self.t)["ready"])
        self.assertFalse(baseline_and_limits([sample(self.t,5000000),sample(self.t+timedelta(hours=1),4899000)],self.t+timedelta(hours=1),self.t)["ready"])
        self.assertFalse(opening_allowed([],self.t.isoformat(),self.t+timedelta(minutes=29)))
        self.assertFalse(opening_allowed([(self.t+timedelta(hours=i)).isoformat() for i in range(4)],None,self.t+timedelta(hours=5)))
    def test_fixture_cannot_activate_real_runner(self):
        path=self.root/"migration_anchor.json";m=json.loads(path.read_text());m["pilot_fixture"]=m.pop("host_activation");path.write_text(canonical(m))
        self.assertFalse(OKXPortfolio(self.root,self.w,fixture_mode=False).pilot_enabled)
        self.assertTrue(OKXPortfolio(self.root,self.w,fixture_mode=True).pilot_enabled)
    def test_official_controller_selects_and_runs_pilot_worker(self):
        from unittest.mock import patch
        from dot_okx_official_cutover import run_controller
        import threading
        seen=[]
        class Fake:
            def __init__(self,*a,**kw):self.stop=threading.Event()
            def _loop(self,name,fn,interval):seen.append(name)
            def slot_step(self):pass
            def risk_step(self):pass
            def fx_step(self):pass
            def funding_step(self):pass
            def spot_step(self):pass
            def pilot_step(self):pass
        class R:
            def entry_allowed(self):return True
            def publish(self):return {"head":"fixture"}
        with patch("dot_active_pilot_supervisor.ActivePilotSupervisor",Fake):
            out=run_controller(self.r,R(),.1)
        self.assertEqual(out["derivative_strategy"],ID)
        self.assertEqual(set(seen),{"slot","risk","fx","funding","spot","pilot"})
    def test_route_without_current_or_explicit_validity_blocks(self):
        from copy import deepcopy
        x=deepcopy(self.appr);at=self.t+timedelta(days=1)
        with self.assertRaisesRegex(Blocked,"same-day"):validate_pilot(x,at,route_current=True)
        x["route_valid_until"]=(self.t+timedelta(hours=35)).isoformat()
        self.assertTrue(validate_pilot(x,at,route_current=True))
    def test_active_policy_blocks_missing_strategy_approval(self):
        with self.assertRaises(Blocked):validate_pilot(self.appr|dict(approved=False),self.clock())
if __name__=="__main__":unittest.main()
