import unittest,threading
from datetime import timedelta
from decimal import Decimal as D
from dot_binance_shadow_supervisor import ShadowSupervisor
from test_dot_binance_shadow_journal import ShadowTests
from test_dot_binance_shadow_journal import millis
class SupervisorTests(ShadowTests):
    def test_risk_nonblocking_during_fx_and_expired_instrument(self):
        t=self.opened();p=self.j.replay()["state"]["derivative"]["position"]
        at=t+timedelta(minutes=30);d=self.deriv(at+timedelta(seconds=1),"75000",uid=99,size=".01")
        # Quote after new signal; actual risk mark above short
        # liquidation threshold. Fixture thread clocks are deterministic.
        calls=[0];lock=threading.Lock()
        def clock():
            with lock:
                calls[0]+=1
                return at+timedelta(seconds=calls[0])
        fx_started=threading.Event();release_fx=threading.Event()
        def capture(archive,venue,kind,market):
            if venue=="upbit":
                fx_started.set();release_fx.wait(2);raise RuntimeError("FX outage fixture")
            return d["mark"] if kind=="mark" else d["book"]
        # risk capture request is at+0.5s. Avoid the FX worker taking fake
        # risk clock advancement by using explicit phase sequence.
        supervisor=ShadowSupervisor(self.j,tiers=d["tiers"],instrument_ref=p["instrument_ref"],clock=clock,capture=capture)
        errors=[]
        def fx():
            try:supervisor.fx_step()
            except RuntimeError as e:errors.append(str(e))
        th=threading.Thread(target=fx);th.start();self.assertTrue(fx_started.wait(1))
        # FX thread has used clock once; risk signal needs a later captured raw.
        d=self.deriv(at+timedelta(seconds=2.7),"75000",uid=100,size=".01")
        out=supervisor.risk_step()
        # Risk filled before FX call returned, using pinned entry instrument older than 15 minutes.
        self.assertTrue(th.is_alive());release_fx.set();th.join()
        self.assertEqual(D(out["qty"]),D(".001"));self.assertEqual(D(self.j.replay()["state"]["derivative"]["position"]["qty"]),D(".001"))
        self.assertTrue(errors)
if __name__=="__main__":unittest.main()
