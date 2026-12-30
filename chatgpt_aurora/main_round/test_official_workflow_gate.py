"""Exercise exact registered official workflow gate shell with gh/git read fixtures."""
import os,subprocess,tempfile,json,pathlib,unittest,re
WORKFLOW=pathlib.Path(__file__).with_name("aurora-official-paper.yml")
# Local published own copy of default branch workflow required for this independent audit.
def script():
 s=WORKFLOW.read_text().split("      - name: Reject unsafe prior workflow handoff\n",1)[1].split("      - uses: actions/checkout",1)[0]
 s=s.split("        run: |\n",1)[1]
 s="\n".join(x[10:] for x in s.splitlines() if x.strip())
 return s.replace("${{ steps.config.outputs.round }}","1")
class GateShell(unittest.TestCase):
 def test_matrix(self):
  with tempfile.TemporaryDirectory() as temp:
   p=pathlib.Path(temp);bin=p/"bin";bin.mkdir()
   gh=bin/"gh";gh.write_text('#!/bin/sh\n[ "$GH_FAIL" = 1 ] && exit 1\nprintf "%s" "$GH_OUTPUT"\n');gh.chmod(0o755)
   git=bin/"git";git.write_text('#!/bin/sh\nprintf "%s refs/heads/aurora-paper-runtime-state-round1\\n" "$REMOTE_SHA"\n');git.chmod(0o755)
   path=p/"host-config/chatgpt_aurora/main_round";path.mkdir(parents=True)
   (path/"official_activation.json").write_text(json.dumps({"reconciliation":{"run_id":7,"remote_commit":"a"*40}}))
   cases=[("none",None,"","a",False,0),("success","success","","a",False,0),
          ("failure","failure","","a",False,1),("cancelled","cancelled","","a",False,1),
          ("timedout","timed_out","","a",False,1),("api_failure",None,"","a",True,1),
          ("manual_reconciled","failure","7","a",False,0),("manual_bad_head","failure","7","b",False,1)]
   for name,result,manual,remote,api,code in cases:
    data=[{"databaseId":8,"status":"in_progress","conclusion":None}]
    if result:data.append({"databaseId":7,"status":"completed","conclusion":result})
    env=os.environ|dict(PATH=str(bin)+":"+os.environ["PATH"],GITHUB_REPOSITORY="fixture/repo",GITHUB_RUN_ID="8",RECONCILED_RUN_ID=manual,GH_FAIL=str(int(api)),GH_OUTPUT=json.dumps(data),REMOTE_SHA=remote*40)
    got=subprocess.run(["bash","-c",script()],cwd=p,env=env,capture_output=True,text=True)
    print(json.dumps(dict(case=name,expected=code,exit=got.returncode,output=got.stdout.strip()),ensure_ascii=False))
    self.assertEqual(got.returncode,code,name)
if __name__=="__main__":unittest.main()
