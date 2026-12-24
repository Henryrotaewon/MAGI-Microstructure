import json
from engine import preflight
r=preflight()
print("AURORA_PREFLIGHT "+json.dumps(r),flush=True)
if not all(x["ok"] for x in r): raise SystemExit(1)
