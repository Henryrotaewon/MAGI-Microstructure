"""Actual cb19 engine: compare missing vs thin other-asset POST_FILL conditions."""
import types,sys,tempfile,json
from pathlib import Path
from decimal import Decimal as D
from datetime import timedelta
m=types.ModuleType('strategy');m.MAX_POS=0;m.trail_width=lambda *a:1;sys.modules['strategy']=m
from target import main_round_runner as r,ledger as l
def q(sym,t,side='sell',depth=10):return l.QuoteRecord('upbit_krw',sym,'exit' if side=='sell' else 'entry',side,D(100),D(depth),t,t)
for mode in ('missing','thin'):
 with tempfile.TemporaryDirectory() as d:
  p=Path(d)/'round1_ledger.json';now=r.ACTIVE_ROUND.end_kst-timedelta(minutes=30);t=D(str(now.timestamp()));a,meta=r._load_state(p)
  for sym in ('KRW-BTC','KRW-ETH'):
   a.execute_spot_trade(quote=q(sym,t-2,'buy'),qty=D(1),signal_ts=t-3,decision_ts=t-1,base_asset=sym[4:]);meta['positions'][sym]={'entry_price':'100','peak_price':'100','opened_ts':str(t-3),'qty':'1'}
  r._save_state(p,a,meta)
  def ob(syms,side):
   if mode=='missing':return [q('KRW-BTC',t+D('.1'),side)]
   if len(syms)>1:return [q('KRW-BTC',t+D('.1'),side),q('KRW-ETH',t+D('.1'),side,depth='.01')]
   return [q(syms[0],t+D('.2'),side,depth='.01' if syms[0]=='KRW-ETH' else 10)]
  actions=r._execute_strategy_cycle(a,meta,now_utc=now,now_ts=t,orderbook_fetcher=ob,hourly_fetcher=lambda s:[],fx_fetcher=lambda ts:([],None),state_path=p)
  b,meta=r._load_state(p)
  print(json.dumps(dict(case=mode,actions=actions,unresolved=meta.get('unresolved_post_fills'),events=[dict(type=e.get('type'),kind=e.get('kind'),nav=e.get('nav_krw'),slot=e.get('slot_key'),reason=e.get('reason')) for e in b.events if e.get('kind')=='POST_FILL']),ensure_ascii=False,default=str))
