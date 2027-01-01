import unittest
from datetime import timedelta
from decimal import Decimal as D
from dot_portfolio_supervisor import PortfolioSupervisor
from test_dot_portfolio_migration import MigrationTests
class SupervisorPortfolioTests(MigrationTests):
    def test_exact_hourly_and_delayed_fx(self):
        p,h,_,_=self.attach();slot=self.t+timedelta(hours=1)
        times=iter([slot+timedelta(milliseconds=200*(1+i)) for i in range(100)])
        def clock():return next(times)
        def capture(archive,venue,kind,market):
            self.assertEqual((venue,kind,market),("upbit","fx_eval","KRW-USDT"))
            return self.fx(archive,slot,slot+timedelta(milliseconds=1600))
        sup=PortfolioSupervisor(p,clock=clock,capture=capture)
        x=sup.slot_step();self.assertEqual(x["kind"],"hourly");self.assertEqual(D(x["nav_krw_component"]),5000000)
        y=sup.fx_step();self.assertEqual(y["status"],"final");self.assertEqual(D(y["nav_krw"]),5000000)
        self.assertEqual(len(p.report()["samples"]),2)
    def test_utc_worker_hourly_replays_round_timezone(self):
        from datetime import timezone
        p,h,_,_=self.attach();slot=self.t+timedelta(hours=1)
        times=iter([(slot+timedelta(milliseconds=200*(1+i))).astimezone(timezone.utc) for i in range(100)])
        def capture(archive,venue,kind,market):
            return self.fx(archive,slot,slot+timedelta(milliseconds=1600))
        sup=PortfolioSupervisor(p,clock=lambda:next(times),capture=capture)
        self.assertTrue(sup.slot_step()["observed"].endswith("+09:00"))
        self.assertEqual(p.replay()["rows"],5)
        self.assertEqual(sup.fx_step()["status"],"final")
        self.assertEqual(p.replay()["rows"],6)
    def test_missed_hour_not_backdated(self):
        p,h,_,_=self.attach();slot=self.t+timedelta(hours=1)
        times=iter([slot+timedelta(seconds=6+i) for i in range(10)])
        sup=PortfolioSupervisor(p,clock=lambda:next(times))
        x=sup.slot_step();self.assertIsNone(x["nav_krw"]);self.assertEqual(x["kind"],"hourly")
        self.assertTrue(p.report()["missing"])
if __name__=="__main__":unittest.main()
