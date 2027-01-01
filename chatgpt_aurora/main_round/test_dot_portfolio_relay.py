import tempfile,unittest,subprocess
from pathlib import Path
from datetime import timedelta
from dot_portfolio_checkpoint import pack
from dot_portfolio_relay import Relay,restore_head
from dot_remote_checkpoint import run
from test_dot_portfolio_migration import MigrationTests
from preflight import Blocked

class RelayTests(MigrationTests):
    def test_two_writers_exact_handoff_and_stale_failclosed(self):
        p,h,_,prior=self.attach()
        bare=self.base/"remote.git";bare.mkdir()
        run(bare,"init","--bare")
        b="aurora-portfolio-shadow-state-r1"
        co=self.base/"writer";co.mkdir();run(co,"init","-b",b)
        run(co,"config","user.email","test@example.invalid");run(co,"config","user.name","fixture")
        run(co,"remote","add","origin",str(bare))
        pack(p,co/"portfolio-checkpoint-shadow-state",h)
        run(co,"add",".");run(co,"commit","-m","initial fixture");run(co,"push","-u","origin",b)
        pub=Relay(co,p)
        stale=self.base/"stale";stale.mkdir();run(stale,"clone","-b",b,str(bare),".")
        next_slot=self.t+timedelta(hours=1);at=next_slot+timedelta(milliseconds=10)
        _,h2=p.submit("new-snapshot","portfolio_snapshot",dict(slot=next_slot,kind="hourly",signal=next_slot),at,expected=h)
        s=pub.publish();self.assertEqual(s["head"],h2)
        fresh=self.base/"fresh";fresh.mkdir();run(fresh,"clone","-b",b,str(bare),".")
        run(fresh,"config","user.email","test@example.invalid");run(fresh,"config","user.name","fixture")
        dst=self.base/"restored"/p.root.name;dst.parent.mkdir()
        q,result=restore_head(fresh,dst,self.w,fixture_mode=True)
        self.assertEqual(result,p.replay(h2))
        self.assertTrue(q.j.path.read_bytes().startswith(prior))
        with self.assertRaisesRegex(Blocked,"remote not verified"):
            restore_head(stale,self.base/"stale-output",self.w,fixture_mode=True)
        self.assertFalse(Relay(fresh,q).publish()["changed"])
    def test_refused_push_preserves_local_and_retries_without_replay(self):
        p,h,_,_=self.attach();bare=self.base/"remote2.git";bare.mkdir();run(bare,"init","--bare")
        b="aurora-portfolio-shadow-state-r1";co=self.base/"writer2";co.mkdir();run(co,"init","-b",b)
        run(co,"config","user.email","test@example.invalid");run(co,"config","user.name","fixture")
        run(co,"remote","add","origin",str(bare));pack(p,co/"portfolio-checkpoint-shadow-state",h)
        run(co,"add",".");run(co,"commit","-m","initial fixture");run(co,"push","-u","origin",b)
        pub=Relay(co,p);old=pub.verify()
        next_slot=self.t+timedelta(hours=1);_,h2=p.submit("next","portfolio_snapshot",dict(slot=next_slot,kind="hourly",signal=next_slot),next_slot+timedelta(milliseconds=10),expected=h)
        hook=bare/"hooks"/"pre-receive";hook.write_text("#!/bin/sh\nexit 1\n");hook.chmod(0o755)
        with self.assertRaisesRegex(Blocked,"push failed"):pub.publish()
        with self.assertRaisesRegex(Blocked,"remote not verified"):pub.verify()
        with self.assertRaisesRegex(Blocked,"handoff not reconciled"):Relay(co,p)
        self.assertEqual(p.replay()["head"],h2)
        pending=run(co,"rev-parse","HEAD").stdout.strip();self.assertNotEqual(pending,old)
        hook.unlink();x=pub.publish()
        self.assertEqual(x["head"],h2);self.assertEqual(x["commit"],pending)
        self.assertEqual(p.replay()["head"],h2)
if __name__=="__main__":unittest.main()
