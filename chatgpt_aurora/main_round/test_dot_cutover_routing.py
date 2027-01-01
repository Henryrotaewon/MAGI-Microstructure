import unittest
from datetime import datetime,timedelta,timezone
from preflight import Blocked
from dot_cutover_routing import *
class CutoverRoutingTests(unittest.TestCase):
    def setUp(self):
        self.t=datetime(2027,1,3,0,tzinfo=timezone.utc)
        self.approval=dict(effective_at=self.t.isoformat(),code_commit="a"*40)
    def job(self,name="Old spot writer",status="completed",conclusion="success",executed=True):
        return dict(id=4,name=name,status=status,conclusion=conclusion,steps=[dict(name="Old PAPER writer execution",started_at=self.t.isoformat() if executed else None,status="completed" if executed else "queued")])
    def test_pending_config_and_notstarted_cancel_do_not_block(self):
        runs=[dict(databaseId=3,status="queued"),dict(databaseId=2,status="completed",conclusion="cancelled"),dict(databaseId=1,status="completed",conclusion="success")]
        js={3:[self.job(status="queued",executed=False)],2:[self.job(conclusion="cancelled",executed=False)],1:[self.job()]}
        self.assertEqual(active_writers(runs,js.__getitem__,OLD_NAMES),[])
        self.assertIsNone(unsafe_prior(runs,js.__getitem__))
    def test_cancel_after_write_still_blocks(self):
        runs=[dict(databaseId=2,status="completed",conclusion="cancelled")]
        self.assertEqual(unsafe_prior(runs,lambda _: [self.job(conclusion="cancelled")])["conclusion"],"cancelled")
    def test_active_writer_blocks_but_checkout_does_not(self):
        r=[dict(databaseId=1,status="in_progress")]
        self.assertEqual(len(active_writers(r,lambda _: [self.job(status="in_progress")],OLD_NAMES)),1)
        self.assertEqual(active_writers(r,lambda _: [self.job(status="in_progress",executed=False)],OLD_NAMES),[])
    def test_scheduled_conflict_and_direct_bridge(self):
        prev=self.t-timedelta(minutes=30)
        self.assertEqual(route_old(prev,self.t,target_exists=False,event="schedule",chain_busy=True),"stop")
        self.assertEqual(route_old(prev,self.t,target_exists=False,event="workflow_dispatch",chain_busy=True),"bridge")
        self.assertEqual(route_old(self.t,self.t,target_exists=False),"await_cutover")
        self.assertEqual(route_old(self.t,self.t,target_exists=True,deferred=True),"stop")
        self.assertEqual(route_old(self.t,self.t,target_exists=False,deferred=True),"spot")
        self.assertEqual(route_old(self.t,self.t,target_exists=False,deferred=True,event="schedule",chain_busy=True),"stop")
    def test_defer_clean_only_and_new_date_approval(self):
        args=dict(target_exists=False,active=[],clean_old=True,unsafe_combined=False)
        now=self.t+timedelta(minutes=9)
        v=defer_record(self.approval,"b"*40,"c"*64,now,**args)
        self.assertTrue(deferred_matches(v,self.approval))
        next_approval=self.approval|dict(effective_at=v["next_eligible_at"],approved_at=now.isoformat())
        self.assertFalse(deferred_matches(v,next_approval))
        self.assertTrue(fresh_approval_after_defer(v,next_approval,target_exists=False))
        self.assertFalse(fresh_approval_after_defer(v,next_approval,target_exists=True))
        self.assertFalse(fresh_approval_after_defer(v,self.approval|dict(approved_at=now.isoformat()),target_exists=False))
        for bad in (dict(target_exists=True),dict(active=[4]),dict(clean_old=False),dict(unsafe_combined=True)):
            with self.assertRaises(Blocked):defer_record(self.approval,"b"*40,"c"*64,now,**(args|bad))
        with self.assertRaises(Blocked):defer_record(self.approval,"b"*40,"c"*64,self.t+timedelta(minutes=7),**args)
if __name__=="__main__":unittest.main()
