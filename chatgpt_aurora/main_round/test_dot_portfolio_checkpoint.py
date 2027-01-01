import unittest
from pathlib import Path
from dot_portfolio_checkpoint import pack,restore
from test_dot_portfolio_migration import MigrationTests
from preflight import Blocked
class CheckpointTests(MigrationTests):
    def test_pack_restart_and_corruption(self):
        p,h,out,prior=self.attach()
        c=self.base/"portfolio-checkpoint-shadow-test";m=pack(p,c,h)
        self.assertEqual(m["source_prefix"],self.head)
        dst=self.base/"next"/"aurora-portfolio-shadow-r1";dst.parent.mkdir()
        q,state=restore(c,dst,self.w,h,fixture_mode=True)
        self.assertEqual(state,p.replay(h))
        journal=c/"checkpoint"/p.j.path.name;journal.write_bytes(journal.read_bytes()+b"\n")
        other=self.base/"next2"/"aurora-portfolio-shadow-r1";other.parent.mkdir()
        with self.assertRaisesRegex(Blocked,"hash mismatch"):restore(c,other,self.w,h,fixture_mode=True)
if __name__=="__main__":unittest.main()
