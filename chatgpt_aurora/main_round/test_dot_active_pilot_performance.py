"""Real entrypoint concurrency and saturated ledger test, synthetic public
market/clock fixtures only; no account or real order, no artificial fills.
"""
import json,time,threading,unittest
from pathlib import Path
from datetime import timedelta
from unittest.mock import patch
from preflight import D,Blocked
from readiness_v2 import canonical
from durable_spot import timestamp
from dot_okx_exception_portfolio import OKXPortfolio
from dot_active_pilot_policy import TARGET100,baseline_and_limits,opening_allowed,risk_profile
from dot_active_pilot_supervisor import ActivePilotSupervisor
from dot_active_pilot_signal import cutoff_of
from dot_portfolio_checkpoint import pack
import test_dot_active_pilot as fixtures

class RuntimeStress(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.ActivePilotTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
    def enable_v2(self):
        f=self.f
        # Create a fresh candidate with the explicitly selected profile,
        # not a change to the published historical anchor.
        from dot_okx_exception_portfolio import copy_okx_prefix
        root=f.base/"v2"/f.root.name;root.parent.mkdir()
        copy_okx_prefix(f.f.old.journal.path.parent,root,f.w,f.f.head)
        p=root/"migration_anchor.json";m=json.loads(p.read_text())
        m["host_activation"]=dict(effective_at=f.t.isoformat(),pilot=f.appr|dict(risk_profile=TARGET100.id))
        p.write_text(canonical(m));f.root=root;f.r=OKXPortfolio(root,f.w,fixture_mode=True)
        f.r.submit("attach","portfolio_attach",dict(source_head=f.f.head,mode="PAPER_CANDIDATE_ONLY"),f.clock(),expected=f.f.head)
        from dot_upbit_route_status import save_response
        def route(root):
            sent,got=f.fresh_time()
            return save_response(root,sent,got,200,"<table><tr><td>입출금</td><td>USDT</td><td>Tron</td><td>정상</td></tr></table>".encode())
        self.route_capture=route
        f.sup=ActivePilotSupervisor(f.r,clock=f.clock,capture=f.capture,signal_capture=f.signal_capture,route_capture=route,remote_entry_guard=lambda:True)
    def fund_v2(self):
        f=self.f
        out=f.sup.pilot_step()
        self.assertLessEqual(D(out["gross_krw"])+D(out["cost_krw"]),D(2500000))
        self.assertGreater(D(out["gross_krw"]),D(2400000))
        f.settle();f.advance(20);f.sup.pilot_step();f.settle()
        f.clock_at=timestamp(f.r.status(f.clock())["state"]["pilot"]["transfer"]["arrival"])+timedelta(seconds=1)
        f.sup.pilot_step();self.assertTrue(f.r.status(f.clock())["state"]["pilot"]["arrival"])
    def test_baseline_missing_midnight_keeps_real_prior(self):
        f=self.f;d=f.t.replace(hour=0)+timedelta(days=1);prior=d-timedelta(hours=1)
        samples=[dict(at=prior.isoformat(),nav_krw="4900000",fx="1350",provisional=False),dict(at=(d+timedelta(hours=1)).isoformat(),nav_krw="4800000",fx="1350",provisional=False)]
        lim=baseline_and_limits(samples,d+timedelta(hours=1),f.t,TARGET100)
        self.assertTrue(lim["ready"]);self.assertEqual(lim["day_start"],D("4900000"));self.assertEqual(lim["day_baseline_at"],prior)
        self.assertFalse(baseline_and_limits(samples[1:],d+timedelta(hours=1),f.t,TARGET100)["ready"])
        with self.assertRaises(Blocked):risk_profile({"risk_profile":"unchecked"})
        self.assertTrue(opening_allowed([],prior,d,TARGET100))
    def test_cached_reads_full_replay_tamper_and_rollback(self):
        f=self.f;f.funded();f.sup.pilot_step()
        original=f.r.j.path.read_bytes();head=f.r.runtime_head()
        from dot_active_pilot_signal import read
        with patch("dot_active_pilot_signal.read",wraps=read) as proof:
            for _ in range(12):f.r.status(f.clock())
            self.assertEqual(proof.call_count,0)
            f.r.replay(head);self.assertGreater(proof.call_count,0)
        f.r.j.path.write_bytes(original[:original.rfind(b"\n",0,-1)+1])
        with self.assertRaisesRegex(Blocked,"prefix changed"):f.r.status(f.clock())
        f.r.j.path.write_bytes(original)
        self.assertEqual(f.r.replay(head)["head"],head)
        with self.assertRaises(Blocked):f.r.submit("bad","portfolio_attach",{},f.clock(),expected=head)
        self.assertEqual(f.r.runtime_head(),head)
    def test_clock_after_lease_expires_slot_no_backdating(self):
        f=self.f;r=f.r;slot=f.t+timedelta(hours=1)
        head=r.runtime_head()
        r.runtime_clock=lambda:slot+timedelta(seconds=5,milliseconds=100)
        with self.assertRaisesRegex(Blocked,"late/duplicate scheduled mark"):
            r.submit("late","portfolio_snapshot",dict(slot=slot,kind="hourly",signal=slot),slot+timedelta(milliseconds=10),expected=head)
        self.assertEqual(r.runtime_head(),head)
        self.assertIn(("hourly",slot),r.status(slot+timedelta(seconds=6))["due"])
    def test_returned_output_cannot_mutate_cached_journal(self):
        f=self.f;f.funded();out=f.sup.pilot_step();head=f.r.runtime_head()
        out["side"]=99
        s=f.r.status(f.clock())
        self.assertNotEqual(s["state"]["pilot"]["latest"]["side"],99)
        self.assertEqual(f.r.replay(head)["head"],head)
    def test_v2_long_profile(self):
        self.enable_v2();f=self.f;self.fund_v2();f.moves=[".02",".02",".02"]
        self.assertEqual(f.sup.pilot_step()["product"],"linear");f.sup.pilot_step()
        p=f.r.status(f.clock())["state"]["derivative"]["position"];self.assertEqual(D(p["lev"]),D(3));self.assertEqual(p["side"],1)
        self.assertLessEqual(D(p["qty"])*D(p["entry"])*D(1350),D(7500000))
        f.settle();f.mark=D(50000);f.sup.risk_step();f.settle()
        self.assertIsNone(f.r.status(f.clock())["state"]["derivative"]["position"])
        f.r.replay()
    def test_v2_short_profile(self):
        self.enable_v2();f=self.f;self.fund_v2();f.moves=["-.02"]*3
        self.assertEqual(f.sup.pilot_step()["side"],-1);f.sup.pilot_step();f.settle()
        p=f.r.status(f.clock())["state"]["derivative"]["position"]
        self.assertEqual((p["side"],D(p["lev"])),(-1,D(3)))
        f.mark=D(48750);f.sup.risk_step();f.settle()
        self.assertIsNone(f.r.status(f.clock())["state"]["derivative"]["position"])
        f.r.replay()
    def test_v2_spot_profile(self):
        self.enable_v2();f=self.f;self.fund_v2();f.moves=[".02",".04",".02"]
        self.assertEqual(f.sup.pilot_step()["product"],"spot");out=f.sup.pilot_step();f.settle()
        self.assertGreater(D(out["gross_krw"]),D(2000000))
        self.assertLessEqual(D(out["gross_krw"])+D(out["cost_krw"]),D(2250000))
        f.prices["KRW-ETH"]=D(5250000);f.sup.risk_step();f.settle()
        self.assertIsNone(f.r.status(f.clock())["state"]["pilot"]["spot_pos"])
        f.r.replay()
    def test_route_exact_asset_network_and_freshness(self):
        from dot_upbit_route_status import save_response,read,parse
        f=self.f;root=f.base/"route";at=f.clock()
        def html(state="입출금",asset="USDT",network="Tron",block="정상"):
            return f"<table><tr><td>{state}</td><td>{asset}</td><td>{network}</td><td>{block}</td></tr></table>".encode()
        self.assertEqual(parse(html())[1:3],["USDT","Tron"])
        self.assertEqual(parse(html(state="출금가능"))[0],"출금가능")
        for b in (html(state="일시중단"),html(asset="TRX"),html(network="Ethereum"),html(block="비활성"),html()+html()):
            with self.assertRaises(Blocked):parse(b)
        ref=save_response(root,at,at,200,html())
        self.assertEqual(read(root,ref,at+timedelta(seconds=60))["ref"],ref)
        with self.assertRaisesRegex(Blocked,"stale"):read(root,ref,at+timedelta(seconds=60,microseconds=1))
        with self.assertRaisesRegex(Blocked,"unavailable"):read(root,save_response(root,at,at,403,b""),at)
    def test_route_closes_after_usdt_buy_no_transfer(self):
        from dot_upbit_route_status import save_response
        self.enable_v2();f=self.f
        self.assertIn("gross_krw",f.sup.pilot_step());f.settle();f.advance(20)
        def closed(root):
            sent,got=f.fresh_time()
            return save_response(root,sent,got,200,"<table><tr><td>일시중단</td><td>USDT</td><td>Tron</td><td>정상</td></tr></table>".encode())
        f.sup.route_capture=closed
        with self.assertRaisesRegex(Blocked,"not confirmed enabled"):f.sup.pilot_step()
        state=f.r.status(f.clock())["state"]
        self.assertIsNone(state["pilot"]["transfer"]);self.assertTrue(state["pilot"]["buy"])
        self.assertFalse(state["spot"]["pending"])
        self.assertFalse(any(x["body"]["payload"]["command"]=="portfolio_transfer" for x in f.r.j.replay()))
    def test_600_signals_1000_rows_six_workers(self):
        self.enable_v2();f=self.f;self.fund_v2();f.moves=[".0001"]*3
        r=f.r;sup=f.sup;base=cutoff_of(f.clock())
        for i in range(600):
            cut=base+timedelta(minutes=15*i)
            f.clock_at=max(f.clock_at,cut+timedelta(milliseconds=100))
            # Due slots (hourly plus 07:30) use actual scheduled observation
            # and a distinct settled FX row; no synthetic timestamp fill.
            while r.status(f.clock())["due"]:
                sup.slot_step();f.settle()
            out=sup.pilot_step();self.assertEqual(out["side"],0)
            if i%6==0:
                at=f.clock()+timedelta(milliseconds=250);f.clock_at=at
                r.submit("extra-mark-"+str(i),"portfolio_mark",dict(signal=at),at)
                f.settle()
        snap=r.replay();rows=snap["rows"];self.assertGreaterEqual(rows,1000)
        self.assertEqual(sum(x["body"]["payload"]["command"]=="portfolio_pilot_signal" for x in r.j.replay()),600)
        next_cut=base+timedelta(minutes=15*600)
        # The 600-count case lands on a non-hour quarter or exact hour
        # depending on starting lock; advance past any intervening slot.
        next_hour=next_cut.replace(minute=0,second=0,microsecond=0)
        if next_hour<next_cut:next_hour+=timedelta(hours=1)
        while next_cut<next_hour:
            f.clock_at=next_cut+timedelta(milliseconds=100)
            while r.status(f.clock())["due"]:sup.slot_step();f.settle()
            sup.pilot_step();next_cut+=timedelta(minutes=15)
        f.moves=[".02",".02",".02"]
        start=next_hour-timedelta(milliseconds=300);origin=time.monotonic()
        f.clock=lambda: start+timedelta(seconds=time.monotonic()-origin)
        def fresh():
            sent=f.clock();time.sleep(.075);return sent,f.clock()
        f.fresh_time=fresh
        sup=ActivePilotSupervisor(r,clock=f.clock,capture=f.capture,signal_capture=f.signal_capture,spot_rehearsal=True,remote_entry_guard=lambda:True)
        # Simultaneously launch the routine checkpoint outside the writer
        # lease and six prod-cadence workers. Actual network latency is
        # replaced by 75ms fixture captures; assess timing, not market alpha.
        results=[];errors=[];stop=threading.Event()
        def cp():
            try:
                with r.lease():head=r._runtime_replay()[-1][-1]["hash"]
                pack(r,f.base/"portfolio-checkpoint-shadow-stress",head,runtime=True)
            except Exception as e:errors.append("checkpoint:"+repr(e))
        def worker(name,fn,interval):
            while not stop.is_set():
                before=time.monotonic()
                try:
                    val=fn();results.append((name,time.monotonic()-before,val))
                except Exception as e:
                    errors.append(name+":"+str(e))
                stop.wait(interval)
        threads=[threading.Thread(target=worker,args=(n,fn,i)) for n,fn,i in (
            ("slot",sup.slot_step,.15),("risk",sup.risk_step,1),("fx",sup.fx_step,2),("funding",sup.funding_step,20),("spot",sup.spot_step,1),("pilot",sup.pilot_step,1))]
        threads.append(threading.Thread(target=cp))
        for th in threads:th.start()
        try:
            deadline=time.monotonic()+12
            while time.monotonic()<deadline:
                z=r.status(f.clock())
                if z["state"]["derivative"]["position"] and not z["obligations"] and not z["state"]["pending_fx"]:break
                time.sleep(.1)
        finally:
            stop.set()
            for th in threads:th.join(20)
        self.assertFalse(any(t.is_alive() for t in threads))
        end=r.replay();report=r.report(end["head"])
        all_rows=r.j.replay();recent=all_rows[rows:]
        hourly=[x["body"] for x in recent if x["body"]["payload"]["command"]=="portfolio_snapshot"]
        entry=[x["body"] for x in recent if x["body"]["payload"]["command"]=="portfolio_open"]
        self.assertEqual(len(hourly),1,errors);self.assertEqual(len(entry),1,errors)
        slot_lag=(timestamp(hourly[0]["at"])-next_hour).total_seconds()
        quote_lag=(timestamp(entry[0]["at"])-timestamp(entry[0]["payload"]["inputs"]["signal"])).total_seconds()
        self.assertLessEqual(slot_lag,5);self.assertLessEqual(quote_lag,5)
        self.assertFalse(report["missing"]);self.assertFalse(report["pending_postfill"])
        self.assertFalse(report["pending_fx"])
        print("SATURATED_BENCHMARK",json.dumps(dict(initial_rows=rows,final_rows=end["rows"],signal_rows=600+sum(x["body"]["payload"]["command"]=="portfolio_pilot_signal" for x in recent),slot_lag_s=slot_lag,entry_quote_lag_s=quote_lag,max_worker_wall_s=max((x[1] for x in results),default=0),max_slot_wall_s=max(x[1] for x in results if x[0]=="slot"),max_pilot_wall_s=max(x[1] for x in results if x[0]=="pilot"),errors=errors),sort_keys=True),flush=True)
