"""Run exact pinned GitHub Actions gate shell from local YAML, fake gh only."""
import json,tempfile,subprocess,os,pathlib
base=pathlib.Path("workflow")
for path in sorted(base.glob("*.yml")):
 text=path.read_text();block=text.split("      - name: Gate against stale state after prior failure\n",1)[1].split("      - uses: actions/checkout",1)[0]
 script=block.split("        run: |\n",1)[1];script="\n".join(x[10:] for x in script.splitlines() if x.strip())+"\n"
 with tempfile.TemporaryDirectory() as d:
  p=pathlib.Path(d);gh=p/'gh';gh.write_text('#!/bin/sh\n[ "$GH_FIX_FAIL" = "yes" ] && exit 1\nprintf "%s" "$GH_FIX_JSON"\n');gh.chmod(0o755)
  for name,c,override,api_fail in [('success','success','false',False),('failure','failure','false',False),('reconciled_manual','failure','true',False),('status_api_error','','false',True),('cancelled','cancelled','false',False),('timed_out','timed_out','false',False)]:
   env=os.environ|{'PATH':str(p)+':'+os.environ['PATH'],'GITHUB_REPOSITORY':'fixture/repo','GITHUB_OUTPUT':str(p/'output'),'GITHUB_RUN_ID':'99','GH_FIX_FAIL':'yes' if api_fail else 'no','GH_FIX_JSON':json.dumps([{'databaseId':88,'conclusion':c}]),'ALLOW_AFTER_FAILURE':override}
   res=subprocess.run(['bash','-e','-c',script],env=env,capture_output=True,text=True)
   print(json.dumps(dict(workflow=path.name,case=name,exit_code=res.returncode,blocked=res.returncode!=0,output=res.stdout.strip(),error=res.stderr.strip()),ensure_ascii=False))
 print(json.dumps(dict(workflow=path.name,artifact_on_safety_failure='steps.safety_push.outcome != \'success\'' in text and 'actions/upload-artifact@v4' in text,gate_on_successor="steps.gate.outcome == 'success' && steps.safety_push.outcome == 'success'" in text),ensure_ascii=False))
