import datetime as dt,os,tempfile,pathlib,json,unittest.mock as mock,yaml
from zoneinfo import ZoneInfo
KST=ZoneInfo("Asia/Seoul")
def at(d,h,m=0):return dt.datetime(2027,1,d,h,m,tzinfo=KST)
wf=yaml.safe_load(pathlib.Path("aurora-official-paper.new.yml").read_text())
script=wf["jobs"]["gated-paper"]["steps"][1]["run"].split("python - <<'PY'\n",1)[1].rsplit("\nPY",1)[0]
dates={"jan1_preopen":(at(1,8,53),"","1"),"jan1_open":(at(1,9),"","1"),"jan8_finish":(at(8,9),"","1"),"gap":(at(9,9),"",None),"jan11_open":(at(11,9),"","2"),"jan18_finish":(at(18,9),"","2"),"jan19_open":(at(19,9),"","3"),"jan26_finish":(at(26,9),"","3"),"too_early":(at(1,2,59),"",None),"manual_before_start":(at(1,2,59),"1",None)}
pinned=dict(approved=True,mode="PAPER_ONLY",scope=["upbit_krw_spot"],rounds=[1,2,3],code_commit="a"*40)
with tempfile.TemporaryDirectory() as tmp:
 old=os.getcwd();os.chdir(tmp)
 path=pathlib.Path("host-config/chatgpt_aurora/main_round/official_activation.json");path.parent.mkdir(parents=True);path.write_text(json.dumps(pinned))
 for name,(instant,req,want) in dates.items():
  class Clock(dt.datetime):
   @classmethod
   def now(cls,tz=None):return instant.astimezone(tz) if tz is not None else instant.replace(tzinfo=None)
  out=pathlib.Path("out");out.write_text("")
  with mock.patch.object(dt,"datetime",Clock),mock.patch.dict(os.environ,{"GITHUB_OUTPUT":str(out.resolve()),"REQUESTED_ROUND":req}):
   try:exec(compile(script,"actual-workflow.py","exec"),{})
   except SystemExit as e:assert e.code==0
  vals=dict(x.split("=",1) for x in out.read_text().splitlines());assert vals["ready"]==str(want is not None).lower() and vals.get("round")==want,(name,vals,want)
  print(name,instant.isoformat(),vals["ready"],vals.get("round"))
 os.chdir(old)
cron=[x["cron"] for x in wf[True]["schedule"]]
assert "53 23 31 12 *" in cron and "53 23 10,18 1 *" in cron and "17,47 * 1-26 1 *" in cron
g=yaml.safe_load(pathlib.Path("aurora-preopen-guard.yml").read_text());assert [q["cron"] for q in g[True]["schedule"]]==["53 19,21 31 12 *","53 19,21 10,18 1 *"]
print("10 actual clock-gate cases and exact UTC cron PASS")
