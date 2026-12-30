"""Independent entry POST_FILL depth fixture; strategy replaced with synthetic signal."""
import types,sys,tempfile,json
from pathlib import Path
from decimal import Decimal as D
from datetime import timedelta
m=types.ModuleType("strategy")
m.MAX_POS=1;m.REGIME_R6=0;m.MAX_WEIGHT=.2;m.MIN_ORDER_KRW=1
m.features=lambda cs,**kw:{"r6":1} if cs==["KRW-BTC"] else None
m.score=lambda f:1;m.momentum=lambda f:True
sys.modules["strategy"]=m
from target import main_round_runner as r,ledger as l
for mode in ("thin","sufficient"):
 with tempfile.TemporaryDirectory() as d:
  p=Path(d)/"round1_ledger.json";now=r.ACTIVE_ROUND.end_kst-timedelta(days=1);t=D(str(now.timestamp()));a,meta=r._load_state(p)
  def ob(syms,side):
   return [l.QuoteRecord("upbit_krw",sym,"sell-init" if side=="sell" else "buy-new",side,D(100),D(".01" if side=="sell" and mode=="thin" else "10"),t+D(".1"),t+D(".1")) for sym in syms]
  actions=r._execute_strategy_cycle(a,meta,now_utc=now,now_ts=t,orderbook_fetcher=ob,hourly_fetcher=lambda s:[s],fx_fetcher=lambda ts:([],None),state_path=p)
  b,meta=r._load_state(p);events=[dict(type=e.get("type"),kind=e.get("kind"),nav=e.get("nav_krw"),reason=e.get("reason")) for e in b.events if e.get("kind")=="POST_FILL"]
  got=dict(case=mode,actions=actions,unresolved=meta.get("unresolved_post_fills"),events=events)
  print(json.dumps(got,ensure_ascii=False,default=str))
  assert any(act["action"]=="BUY" for act in actions)
  if mode=="thin":
   assert any(e["type"]=="MISSED_SNAPSHOT" and e["nav"] is None for e in events)
   assert meta["unresolved_post_fills"][0]["status"]=="UNRESOLVED_INSUFFICIENT_DEPTH"
  else:
   assert any(e["type"]=="SNAPSHOT" and e["nav"] is not None for e in events)
