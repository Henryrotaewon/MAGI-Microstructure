import json,unittest,yaml,types
from datetime import datetime,timedelta
from pathlib import Path
# Test the actual published YAML script, not a second implementation.
source=yaml.safe_load(Path("aurora-preopen-guard.yml").read_text())["jobs"]["guard"]["steps"][0]["run"].split("python - <<'PY'\n",1)[1].rsplit("\nPY",1)[0]
g=types.ModuleType("guard")
exec(compile(source,"guard.py","exec"),g.__dict__)
def at(h,m,day=3):return datetime(2027,1,day,h,m,tzinfo=g.KST)
def manifest():
 return dict(approved=True,mode="PAPER_ONLY",scope=["upbit_krw_spot"],rounds=[1,2,3],code_commit="a"*40,rules_url=g.RULES,v4_fixture_sha256=g.V4,approved_at="2027-01-02T13:00:00+09:00",host_approval_ref="https://example.com/approval",independent_audit_commit="b"*40,rehearsal_run_id=1,preliminary_frozen=True,runtime_verified=True)
class Fake:
 def __init__(self,t=at(4,53),a=None,runs=None,state=False,change=None,visible=True):
  self.t=t;self.a=a;self.r=runs or [];self.state=state;self.change=change;self.visible=visible;self.calls=[];self.n=0
 def clock(self):return self.t
 def sleep(self,s):self.t+=timedelta(seconds=s)
 def approval(self):
  self.n+=1
  if self.change and self.n>=2:return self.change(self.a)
  return self.a
 def runs(self):return self.r
 def state_exists(self,n):return self.state
 def dispatch(self,n):
  self.calls.append((n,self.t))
  if self.visible:self.r=[dict(databaseId=99,status="queued",conclusion=None)]+self.r
 def execute(self,event="schedule"): return g.run(self,self.clock,self.sleep,event)
class Checks(unittest.TestCase):
 def test_push(self):
  f=Fake(a=manifest());self.assertEqual(f.execute("push"),"STAGED_ONLY_PUSH");self.assertEqual(f.n,0)
 def test_no_approval(self):
  f=Fake();self.assertEqual(f.execute(),"STAGED_ONLY_NO_APPROVAL");self.assertFalse(f.calls)
 def test_all_rounds(self):
  for r,d in enumerate(g.DATES,1):
   f=Fake(at(4,53,d),manifest());self.assertEqual(f.execute(),"OFFICIAL_DISPATCH_VISIBLE");self.assertEqual(f.calls,[(r,at(8,35,d))])
 def test_late_schedule(self):
  f=Fake(at(7,10),manifest());self.assertEqual(f.execute(),"OFFICIAL_DISPATCH_VISIBLE");self.assertEqual(f.calls,[(1,at(8,35))])
 def test_after_target(self):
  f=Fake(at(8,56),manifest());self.assertEqual(f.execute(),"OFFICIAL_DISPATCH_VISIBLE");self.assertEqual(f.calls,[(1,at(8,56))])
 def test_outside(self):
  for t in (at(4,44),at(9,0),at(5,0,4)):
   f=Fake(t,manifest());self.assertEqual(f.execute(),"OUTSIDE_PREOPEN");self.assertFalse(f.calls)
 def test_invalid_fields(self):
  for key,value in [("approved",False),("scope",["futures"]),("code_commit","aaa"),("runtime_verified",False),("rounds",[2]),("approved_at","2027-01-03T10:00:00+09:00"),("independent_audit_commit",""),("rules_url","bad"),("v4_fixture_sha256","bad"),("preliminary_frozen",False)]:
   m=manifest();m[key]=value;f=Fake(a=m);self.assertEqual(f.execute(),"STAGED_ONLY_NO_APPROVAL",key);self.assertFalse(f.calls)
 def test_revoked(self):
  f=Fake(a=manifest(),change=lambda a:None);self.assertEqual(f.execute(),"APPROVAL_NOT_CURRENT");self.assertFalse(f.calls)
 def test_active(self):
  for status in ("queued","in_progress","waiting","pending","requested"):
   f=Fake(a=manifest(),runs=[dict(databaseId=1,status=status,conclusion=None)]);self.assertEqual(f.execute(),"OFFICIAL_ALREADY_ACTIVE");self.assertFalse(f.calls)
 def test_failed(self):
  f=Fake(a=manifest(),runs=[dict(databaseId=1,status="completed",conclusion="failure")]);self.assertEqual(f.execute(),"PRIOR_UNSAFE");self.assertFalse(f.calls)
 def test_state(self):
  f=Fake(a=manifest(),state=True);self.assertEqual(f.execute(),"ROUND_STATE_EXISTS");self.assertFalse(f.calls)
 def test_no_visible_dispatch_never_repeat(self):
  f=Fake(a=manifest(),visible=False);self.assertRaisesRegex(RuntimeError,"no redispatch",f.execute);self.assertEqual(len(f.calls),1)
 def test_github_read_error(self):
  f=Fake(a=manifest());f.runs=lambda:(_ for _ in ()).throw(RuntimeError("API failure"));self.assertRaisesRegex(RuntimeError,"API failure",f.execute);self.assertFalse(f.calls)
if __name__=="__main__":unittest.main(verbosity=2)
