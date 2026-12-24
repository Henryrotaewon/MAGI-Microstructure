"""Public live data contract test; no trade and no changes to tournament state."""
import json
from arena import preflight

if __name__=="__main__":
    results=preflight()
    print("PUBLIC_CONNECTIVITY "+json.dumps(results),flush=True)
    if not all(r["ok"] for r in results): raise SystemExit(1)
