"""Install only reviewed routing dependencies; run actual workflow decision
blocks and retry/recovery commands with fake clock and fake GitHub/Git.
No network or live mutation.
"""
import json,os,re,shutil,subprocess,sys,textwrap,tempfile,unittest,hashlib
from pathlib import Path
from datetime import datetime,timedelta,timezone
from preflight import Blocked
from dot_cutover_routing import recover_old_after_failed_cutover
BASE=Path(__file__).resolve().parent
OLD=BASE/"aurora-official-paper-GUARDED-STAGED.yml"
NEW=BASE/"aurora-okx-official-cutover-STAGED.yml"
INSTALL=("dot_cutover_routing.py","preflight.py","durable_spot.py","readiness_v2.py")
SOURCE="aurora-paper-runtime-state-round1"
TARGET="aurora-paper-runtime-portfolio-state-round1"
EFF=datetime(2027,1,2,0,tzinfo=timezone.utc)
def blocks(path):
    # Exact embedded Python body; the YAML indentation is the only removal.
    return [textwrap.dedent(x) for x in re.findall(r"python - <<'PY'\n(.*?)\n          PY",path.read_text(),re.S)]
def step_shell(path,step_name):
    p=path.read_text().split("      - name: "+step_name+"\n",1)[1]
    body=p.split("        run: |\n",1)[1]
    return textwrap.dedent(re.split(r"\n(?= {0,8}\S)",body,maxsplit=1)[0])
def approval():
    return dict(approved=True,mode="PAPER_ONLY",scope=["upbit_krw_spot","binance_usdt_perp_okx_btcusdt"],
        round=1,code_commit="a"*40,source_state_branch=SOURCE,target_state_branch=TARGET,
        effective_at=EFF.isoformat(),approved_at=(EFF-timedelta(hours=2)).isoformat(),
        old_routing_guard_sha256=hashlib.sha256(OLD.read_bytes()).hexdigest())
class MinimalInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name);self.host=self.base/"host-config"
        code=self.host/"chatgpt_aurora/main_round";code.mkdir(parents=True)
        for n in INSTALL:shutil.copyfile(BASE/n,code/n)
        wf=self.host/".github/workflows";wf.mkdir(parents=True)
        shutil.copyfile(OLD,wf/"aurora-official-paper.yml");shutil.copyfile(NEW,wf/"aurora-okx-official-cutover.yml")
        (code/"official_activation.json").write_text(json.dumps(dict(approved=True,mode="PAPER_ONLY",scope=["upbit_krw_spot"],code_commit="b"*40,rounds=[1,2,3])))
        (code/"official_okx_activation.json").write_text(json.dumps(approval()))
        self.code=code;self.output=self.base/"github_output"
        self.env=dict(os.environ,GITHUB_OUTPUT=str(self.output),GITHUB_REPOSITORY="Henryrotaewon/MAGI-Microstructure",
                      GITHUB_RUN_ID="99",REQUESTED_ROUND="1",OLD_JOB_INPUT="100",EVENT="workflow_dispatch")
        self.env.pop("PYTHONPATH",None)
    def exercise(self,body,at,*,cwd):
        # Execute the workflow's actual code unchanged, under -I and mocked
        # OS/GitHub boundary. A full candidate checkout isn't on sys.path.
        wrapper=f"""
import datetime,subprocess,sys
from pathlib import Path
Real=datetime.datetime
class Frozen(Real):
 @classmethod
 def now(cls,tz=None):return cls.fromisoformat({at.isoformat()!r}).astimezone(tz)
datetime.datetime=Frozen
def check_output(cmd,**kw):
 if cmd[:3]==["gh","run","list"]:return "[]"
 raise AssertionError(cmd)
def run(cmd,**kw):
 if cmd[0]=="git":
  if "ls-remote" in cmd:
   if cmd[-1].endswith({TARGET!r}):return subprocess.CompletedProcess(cmd,2,"","")
   if cmd[-1].endswith({SOURCE!r}):return subprocess.CompletedProcess(cmd,0,"c"*40+" refs/heads/"+{SOURCE!r}+"\\n","")
  if "fetch" in cmd:return subprocess.CompletedProcess(cmd,0,"","")
  if "show" in cmd and cmd[-1]=="FETCH_HEAD:cutover_deference.json":return subprocess.CompletedProcess(cmd,128,"","")
 raise AssertionError(cmd)
subprocess.check_output=check_output
subprocess.run=run
exec(compile({body!r},"workflow-decision","exec"),{{"__name__":"__main__"}})
"""
        self.output.unlink(missing_ok=True)
        r=subprocess.run([sys.executable,"-I","-c",wrapper],cwd=cwd,env=self.env,text=True,capture_output=True)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
        return dict(x.split("=",1) for x in self.output.read_text().splitlines())
    def test_old_first_route_only_installed_four_modules(self):
        self.assertEqual(sorted(p.name for p in self.code.glob("*.py")),sorted(INSTALL))
        result=self.exercise(blocks(OLD)[0],EFF-timedelta(minutes=30),cwd=self.base)
        self.assertEqual(result["ready"],"true");self.assertEqual(result["route_mode"],"bridge")
    def test_old_writer_recheck_uses_same_minimal_install(self):
        result=self.exercise(blocks(OLD)[1],EFF+timedelta(minutes=9),cwd=self.base)
        self.assertEqual(result["ready"],"true");self.assertEqual(result["route_mode"],"fallback")
    def test_new_first_route_only_installed_four_modules(self):
        self.assertEqual(sorted(p.name for p in self.code.glob("*.py")),sorted(INSTALL))
        result=self.exercise(blocks(NEW)[0],EFF+timedelta(minutes=3),cwd=self.host)
        self.assertEqual(result,dict(ready="true",commit="a"*40,old_job="100"))
    def test_install_detects_missing_dependency(self):
        (self.code/"preflight.py").unlink()
        with self.assertRaisesRegex(AssertionError,"ModuleNotFoundError"):
            self.exercise(blocks(NEW)[0],EFF+timedelta(minutes=3),cwd=self.host)

    def test_actual_recovery_script_with_minimal_install(self):
        body=blocks(NEW)[1]
        self.assertIn("needs.combined.result == 'failure'",NEW.read_text().split("  recover-old:",1)[1])
        self.assertNotIn("concurrency:",NEW.read_text().split("  recover-old:",1)[1])
        for rc in (0,2,128):
            log=self.base/"recovery_dispatch_calls";log.unlink(missing_ok=True)
            wrapper=f"""
import datetime,subprocess,json
from pathlib import Path
Real=datetime.datetime
class Frozen(Real):
 @classmethod
 def now(cls,tz=None):return cls.fromisoformat({(EFF+timedelta(minutes=8)).isoformat()!r}).astimezone(tz)
datetime.datetime=Frozen
def run(cmd,**kw):
 if cmd[0]=="git" and "ls-remote" in cmd and cmd[-1]=="refs/heads/"+{TARGET!r}:
  return subprocess.CompletedProcess(cmd,{rc},"d"*40+" refs/heads/"+{TARGET!r}+chr(10) if {rc}==0 else "","")
 if cmd[:3]==["gh","workflow","run"]:
  with Path({str(log)!r}).open("a") as f:f.write(json.dumps(cmd)+chr(10))
  return subprocess.CompletedProcess(cmd,0)
 raise AssertionError(cmd)
subprocess.run=run
exec(compile({body!r},"recovery-decision","exec"),{{"__name__":"__main__"}})
"""
            result=subprocess.run([sys.executable,"-I","-c",wrapper],cwd=self.host,env=self.env,text=True,capture_output=True)
            if rc==2:
                self.assertEqual(result.returncode,0,result.stderr);self.assertIn("old_dispatch_accepted",result.stdout)
                self.assertEqual(json.loads(log.read_text()),["gh","workflow","run","aurora-official-paper.yml","--repo","Henryrotaewon/MAGI-Microstructure","--ref","main","-f","round=1"])
            else:
                self.assertFalse(log.exists())
                if rc==0:self.assertEqual(result.returncode,0,result.stderr);self.assertIn("target_exists",result.stdout)
                else:self.assertNotEqual(result.returncode,0);self.assertIn("target ref could not be verified",result.stderr)

class DispatchRetryTests(unittest.TestCase):
    def run_shell(self,body,failures,*,cutover="0"):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);log=root/"log";gh=root/"gh";sl=root/"sleep"
            gh.write_text("""#!/bin/bash
if [[ "$1" = api ]]; then echo 100; exit 0; fi
echo "$*" >> "$LOG"
n=$(wc -l < "$LOG")
if (( n <= FAILURES )); then exit 1; fi
exit 0
""");gh.chmod(0o755)
            sl.write_text('#!/bin/bash\necho "$1" >> "$SLEEP_LOG"\n');sl.chmod(0o755)
            env=dict(os.environ,PATH=str(root)+":"+os.environ["PATH"],LOG=str(log),SLEEP_LOG=str(root/"sleeps"),FAILURES=str(failures),GITHUB_REPOSITORY="Henryrotaewon/MAGI-Microstructure",GITHUB_RUN_ID="99",ROUND="1",CUTOVER=cutover,OLD_JOB="100")
            r=subprocess.run(["bash","-c",body],env=env,text=True,capture_output=True)
            return r,log.read_text().splitlines(),(root/"sleeps").read_text().splitlines() if (root/"sleeps").exists() else []
    def test_old_normal_and_cutover_retry_thrice(self):
        body=step_shell(OLD,"Direct verified successor outside writer lock")
        for mode,wf in [("0","aurora-official-paper.yml"),("1","aurora-okx-official-cutover.yml")]:
            r,calls,waits=self.run_shell(body,2,cutover=mode)
            self.assertEqual(r.returncode,0,r.stderr);self.assertEqual(len(calls),3);self.assertTrue(all(wf in x for x in calls));self.assertEqual(waits,["15","15"])
            r,calls,waits=self.run_shell(body,3,cutover=mode)
            self.assertEqual(r.returncode,1);self.assertEqual(len(calls),3);self.assertEqual(waits,["15","15"])
    def test_new_three_retries_and_persistent_failure(self):
        body=step_shell(NEW,"Dispatch verified continuation after writer completion")
        for fail,code in [(0,0),(2,0),(3,1)]:
            r,calls,waits=self.run_shell(body,fail)
            self.assertEqual(r.returncode,code,r.stderr);self.assertEqual(len(calls),1 if fail==0 else 3)
            self.assertEqual(waits,[] if fail==0 else ["15","15"])
    def test_recovery_waits_and_retries_then_dispatches(self):
        now=[EFF+timedelta(minutes=7,seconds=45)];calls=[];waits=[]
        def sleep(n):waits.append(n);now[0]+=timedelta(seconds=n)
        def dispatch():calls.append(now[0]);return len(calls)==3
        status=recover_old_after_failed_cutover(approval(),clock=lambda:now[0],remote_target=lambda:False,dispatch=dispatch,sleep=sleep)
        self.assertEqual(status,"old_dispatch_accepted")
        self.assertEqual(calls,[EFF+timedelta(minutes=8,seconds=i) for i in (0,15,30)])
        self.assertEqual(waits,[15,15,15])
    def test_recovery_target_appears_while_waiting_or_retrying(self):
        for threshold in (EFF+timedelta(minutes=7),EFF+timedelta(minutes=7,seconds=50),EFF+timedelta(minutes=8,seconds=10)):
            now=[EFF+timedelta(minutes=7,seconds=45)];calls=[]
            def sleep(n):now[0]+=timedelta(seconds=n)
            def dispatch():calls.append(now[0]);return False
            status=recover_old_after_failed_cutover(approval(),clock=lambda:now[0],remote_target=lambda:now[0]>=threshold,dispatch=dispatch,sleep=sleep)
            self.assertEqual(status,"target_exists")
            self.assertEqual(len(calls),int(threshold>EFF+timedelta(minutes=8)))
    def test_recovery_unknown_target_or_persistent_failure(self):
        now=[EFF+timedelta(minutes=9)];calls=[]
        def unknown():raise Blocked("target unknown")
        with self.assertRaisesRegex(Blocked,"unknown"):
            recover_old_after_failed_cutover(approval(),clock=lambda:now[0],remote_target=unknown,dispatch=lambda:calls.append(1),sleep=lambda _:None)
        self.assertEqual(calls,[])
        with self.assertRaisesRegex(Blocked,"three times"):
            recover_old_after_failed_cutover(approval(),clock=lambda:now[0],remote_target=lambda:False,dispatch=lambda:calls.append(1) or False,sleep=lambda _:None)
        self.assertEqual(len(calls),3)
if __name__=="__main__":unittest.main()
