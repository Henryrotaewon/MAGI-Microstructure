"""Local, non-scored atomic append tests; all faults injected independently."""
import unittest,tempfile
from unittest.mock import patch
from pathlib import Path
from datetime import datetime,timedelta
from concurrent.futures import ThreadPoolExecutor
from preflight import KST
from readiness_v2 import CandidateJournal,RoundWindow,RULES_URL
T=datetime(2027,1,3,9,tzinfo=KST);W=RoundWindow(1,T,T+timedelta(hours=2),RULES_URL)
class AtomicTest(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.p=Path(self.tmp.name)/"aurora-candidate-r1.jsonl";self.j=CandidateJournal(self.p,W)
  self.h=self.j.append(T,"snapshot",{"id":0});self.old=self.p.read_bytes()
 def tearDown(self):self.tmp.cleanup()
 def test_failed_replace_preserves_prior(self):
  with patch("readiness_v2.os.replace",side_effect=OSError("injected before atomic rename")):
   with self.assertRaises(OSError):self.j.append(T,"snapshot",{"id":1})
  self.assertEqual(self.p.read_bytes(),self.old)
  self.assertEqual(CandidateJournal(self.p,W).replay(expected_head=self.h)[0]["body"]["payload"]["id"],0)
  h=self.j.append(T,"snapshot",{"id":1});self.assertEqual(len(self.j.replay(expected_head=h)),2)
  self.assertTrue(self.p.read_bytes().startswith(self.old))
 def test_failed_fsync_preserves_prior(self):
  with patch("readiness_v2.os.fsync",side_effect=OSError("injected before file data sync")):
   with self.assertRaises(OSError):self.j.append(T,"snapshot",{"id":1})
  self.assertEqual(self.p.read_bytes(),self.old)
  self.assertEqual(len(self.j.replay(expected_head=self.h)),1)
 def test_uncertain_after_rename_replay_finds_full_new_row(self):
  import os
  orig=os.fsync;calls=[]
  def sync(fd):
   calls.append(fd)
   if len(calls)==2:raise OSError("injected after rename before directory sync")
   return orig(fd)
  with patch("readiness_v2.os.fsync",side_effect=sync):
   with self.assertRaises(OSError):self.j.append(T,"snapshot",{"id":1})
  rows=CandidateJournal(self.p,W).replay()
  self.assertEqual([r["body"]["payload"]["id"] for r in rows],[0,1])
  self.assertTrue(self.p.read_bytes().startswith(self.old))
  self.assertNotEqual(rows[-1]["hash"],self.h)
 def test_concurrent_atomic_appends_use_stable_lock(self):
  def add(i):return CandidateJournal(self.p,W).append(T,"snapshot",{"id":i})
  with ThreadPoolExecutor(max_workers=8) as pool:heads=list(pool.map(add,range(1,21)))
  rows=self.j.replay();self.assertEqual(len(rows),21)
  self.assertTrue(self.p.read_bytes().startswith(self.old));self.assertEqual(len(set(heads)),20)
  self.assertEqual({x["body"]["payload"]["id"] for x in rows},set(range(21)))
if __name__=="__main__":unittest.main()
