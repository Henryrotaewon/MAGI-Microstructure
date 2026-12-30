"""Re-run 83c7a35 independent fault scenarios on fixed 71c4240. Actual state files; no strategy/real orders."""
import sys,types,tempfile,json
from pathlib import Path
from decimal import Decimal as D
from datetime import timedelta
from unittest.mock import patch
strategy=types.ModuleType("strategy");strategy.MAX_POS=0;strategy.trail_width=lambda *a:1;sys.modules['strategy']=strategy
from target import main_round_runner as r, ledger as l
def emit(k,v):print(json.dumps({k:v},ensure_ascii=False,default=str))
def quote(sym,ts,side='sell',price=100,version='same',depth=10):
 return l.QuoteRecord('upbit_krw',sym,version,side,D(price),D(depth),ts,ts)
now=r.ACTIVE_ROUND.start_kst+timedelta(hours=1);t=D(str(now.timestamp()));calls=[]
def fail(*a):raise TimeoutError("fault")
def bad_then_good(syms,side):
 calls.append(side)
 if len(calls)<=2:raise TimeoutError("fault")
 return [quote(s,t,side) for s in syms]
def fx(s):return [],None
def seed(path,at=t):
 a,m=r._load_state(path);a.execute_spot_trade(quote=quote('KRW-BTC',at,'buy'),qty=D(1),signal_ts=at-1,decision_ts=at+D('.001'),base_asset='BTC');r._save_state(path,a,m);return a,m
with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp);path=lambda n:root/n/'round1_ledger.json'
 emit('retry',r._fetch_batch_quotes_with_retry(['KRW-BTC'],'sell',orderbook_fetcher=bad_then_good)[1:])
 emit('retry_total',r._fetch_batch_quotes_with_retry(['KRW-BTC'],'sell',orderbook_fetcher=fail)[1:])
 emit('retry_empty',r._fetch_batch_quotes_with_retry(['KRW-BTC'],'sell',orderbook_fetcher=lambda *a:[])[1:])
 p=path('depth');a,m=seed(p);b,m2=r._load_state(p)
 try:b.execute_spot_trade(quote=quote('KRW-BTC',t,'buy'),qty=D(1),signal_ts=t-1,decision_ts=t+D('.001'),base_asset='BTC');duplicate='accepted'
 except Exception as e:duplicate='blocked: '+str(e)
 emit('book_usage_restore',dict(before=str(a.used_book_qty),after=str(b.used_book_qty),duplicate=duplicate))
 old=p.read_bytes();b.record_quote_error(phase='audit',symbols=['KRW-BTC'],side='buy',error='fixture',at_ts=t)
 with patch.object(r.os,'replace',side_effect=OSError('torn before replace')):
  try:r._save_state(p,b,m2)
  except OSError:pass
 restored,_=r._load_state(p)
 emit('atomic_write',dict(original_bytes_unchanged=old==p.read_bytes(),restored_events=len(restored.events),expected_events=len(a.events)))
 p=path('partial');seed(p)
 res=r.run_once(p.parent,now_utc=now,orderbook_fetcher=lambda syms,side:[quote('KRW-ETH',t,side)],fx_fetcher=fx,hourly_fetcher=lambda s:[])
 emit('partial_book',res)
 for gap in (120,900):
  p=path('outage'+str(gap));seed(p)
  rr=r.run_once(p.parent,now_utc=now,orderbook_fetcher=fail,fx_fetcher=fx,hourly_fetcher=lambda s:[])
  now2=now+timedelta(seconds=gap);t2=D(str(now2.timestamp()))
  res=r.run_once(p.parent,now_utc=now2,orderbook_fetcher=lambda syms,side:[quote(s,t2,side,price=200,version='fresh') for s in syms],fx_fetcher=fx,hourly_fetcher=lambda s:[])
  led,me=r._load_state(p)
  emit('outage_recovery_'+str(gap),dict(first=rr,second=res,snapshots=[(x.get('type'),x.get('kind'),x.get('ref_ts'),x.get('nav_krw')) for x in led.events if x['type'] in ('SNAPSHOT','MISSED_SNAPSHOT')]))
 # Same crash between actual exit save and POST_FILL snapshot.
 now3=r.ACTIVE_ROUND.end_kst-timedelta(minutes=30);t3=D(str(now3.timestamp()))
 p=path('postfill');a,m=seed(p,t3-2);m['positions']['KRW-BTC']={'entry_price':'100','peak_price':'100','opened_ts':str(t3-3),'qty':'1'};r._save_state(p,a,m)
 ob=lambda syms,side:[quote(s,t3+D('.1'),side,version='exit') for s in syms]
 def crash(*a,**k):raise SystemExit('fixture crash')
 with patch.object(r,'_record_valuation_slot',side_effect=crash):
  try:r._execute_strategy_cycle(a,m,now_utc=now3,now_ts=t3,orderbook_fetcher=ob,hourly_fetcher=lambda s:[],fx_fetcher=fx,state_path=p)
  except SystemExit:pass
 b,m2=r._load_state(p);before=list(m2['pending_post_fills'])
 result=r._recover_pending_post_fills(b,m2,now_ts=t3+D('1'),fx_fetcher=fx,state_path=p)
 b2,m3=r._load_state(p);result2=r._recover_pending_post_fills(b2,m3,now_ts=t3+D('2'),fx_fetcher=fx,state_path=p)
 emit('postfill_crash',dict(before=before,recovered=result,second=result2,final_count=len([e for e in b2.events if e.get('kind')=='POST_FILL']),positions=m3['positions']))
 # MDD and integrity of saved balances.
 b=l.AppendOnlyLedger();b.init_cash('upbit_krw',D(5000000));b.record_snapshot(kind='START',ref_ts=D(0),nav_krw=D(5000000));b.record_snapshot(kind='HOURLY',ref_ts=D(3600),nav_krw=D(4900000),fx_status='PROVISIONAL')
 emit('provisional_mdd',dict(expected=2,actual=l.compute_ranking_mdd([x for x in b.events if x['type']=='SNAPSHOT'])['max_drawdown_pct']))
 p=path('balance_integrity');a,m=seed(p);d=json.loads(p.read_text());d['balances']['upbit_krw']['KRW']='6000000';p.write_text(json.dumps(d))
 try:r._load_state(p);res='accepted'
 except ValueError as e:res='blocked: '+str(e)
 emit('balance_integrity',res)

with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp);p=root/'round1_ledger.json';now=r.ACTIVE_ROUND.end_kst-timedelta(minutes=30);t=D(str(now.timestamp()));a,m=r._load_state(p)
 for sym in ['KRW-BTC','KRW-ETH']:
  a.execute_spot_trade(quote=quote(sym,t-2,'buy'),qty=D(1),signal_ts=t-3,decision_ts=t-1,base_asset=sym[4:]);m['positions'][sym]={'entry_price':'100','peak_price':'100','opened_ts':str(t-3),'qty':'1'}
 r._save_state(p,a,m)
 def ob(syms,side):return [quote('KRW-BTC',t+D('.1'),side,version='exit')]
 actions=r._execute_strategy_cycle(a,m,now_utc=now,now_ts=t,orderbook_fetcher=ob,hourly_fetcher=lambda s:[],fx_fetcher=fx,state_path=p)
 b,m2=r._load_state(p)
 emit('partial_postfill',dict(actions=actions,pending=m2['pending_post_fills'],events=[(e.get('type'),e.get('kind'),e.get('deferred_slots')) for e in b.events],recovery=r._recover_pending_post_fills(b,m2,now_ts=t+1,fx_fetcher=fx,state_path=p)))
with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp);p=root/'round1_ledger.json';now=r.ACTIVE_ROUND.start_kst+timedelta(hours=1);t=D(str(now.timestamp()));a,m=seed(p,t-100)
 res=r.run_once(root,now_utc=now,orderbook_fetcher=lambda syms,side:[quote(s,t-60,side,price=200,version='stale',depth='.01') for s in syms],fx_fetcher=fx,hourly_fetcher=lambda s:[])
 b,m=r._load_state(p)
 emit('stale_thin_nav',dict(held='1',max_executable_at_quote='.001',response_nav=res['nav_krw_rounded'],recorded_slots=res['recorded_slots'],hourly=[e for e in b.events if e.get('kind')=='HOURLY']))
