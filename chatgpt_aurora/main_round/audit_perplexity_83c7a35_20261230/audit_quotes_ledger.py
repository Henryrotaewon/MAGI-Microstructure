"""Independent pinned-code quote, valuation and persistence fault tests; no strategy execution."""
import sys,types
from decimal import Decimal as D
from datetime import timedelta
strategy=types.ModuleType("strategy")
strategy.MAX_POS=0
strategy.trail_width=lambda *args:1
sys.modules["strategy"]=strategy
from target import main_round_runner as r, ledger as l
class P:
 """In-memory path; simulates a torn write deterministically."""
 def __init__(self,fail=False):self.s=None;self.fail=fail
 @property
 def parent(self):return self
 def mkdir(self,*a,**k):pass
 def exists(self):return self.s is not None
 def __truediv__(self,x):return self
 def write_text(self,s,**k):
  if self.fail:self.s=s[:40];raise OSError("torn write")
  self.s=s
 def read_text(self,**k):return self.s
def quote(sym,ts,side="sell",price=100,version="same",depth=10):
 return l.QuoteRecord("upbit_krw",sym,version,side,D(price),D(depth),ts,ts)
now=r.ACTIVE_ROUND.start_kst+timedelta(hours=1);t=D(str(now.timestamp()));calls=[]
def bad_then_good(syms,side):
 calls.append(side)
 if len(calls)<=2:raise TimeoutError("fault")
 return [quote(s,t,side) for s in syms]
def fail(*a):raise TimeoutError("fault")
def fx(s):return [],None
print("retry",r._fetch_batch_quotes_with_retry(["KRW-BTC"],"sell",orderbook_fetcher=bad_then_good)[1:])
print("retry_total",r._fetch_batch_quotes_with_retry(["KRW-BTC"],"sell",orderbook_fetcher=fail)[1:])
p=P();a,meta=r._load_state(p)
a.execute_spot_trade(quote=quote("KRW-BTC",t,"buy"),qty=D(1),signal_ts=t-1,decision_ts=t+D(".001"),base_asset="BTC")
r._save_state(p,a,meta);b,m=r._load_state(p)
print("book_uses_pre_post",a.used_book_qty,b.used_book_qty)
try:
 x=b.execute_spot_trade(quote=quote("KRW-BTC",t,"buy"),qty=D(1),signal_ts=t-1,decision_ts=t+D(".001"),base_asset="BTC")
 print("duplicate_book_accepted",x["qty"],"total",b.balances["upbit_krw"]["BTC"])
except Exception as e:print("duplicate_book_blocked",str(e))
p.fail=True
try:r._save_state(p,b,m)
except OSError:pass
try:r._load_state(p)
except Exception as e:print("torn_write_reload",type(e).__name__)
p=P();a,m=r._load_state(p)
a.execute_spot_trade(quote=quote("KRW-BTC",t,"buy"),qty=D(1),signal_ts=t-1,decision_ts=t+D(".001"),base_asset="BTC")
r._save_state(p,a,m)
def partial(syms,side):return [quote("KRW-ETH",t,side)]
res=r.run_once(p,now_utc=now,orderbook_fetcher=partial,fx_fetcher=fx,hourly_fetcher=lambda s:[])
print("partial_book",res["status"],res["valuation_quote_error"],res["nav_krw_rounded"],"expected full NAV",r._compute_spot_nav_krw(a,{"KRW-BTC":D(100)}),"records",res["recorded_slots"])
p=P();a,m=r._load_state(p)
a.execute_spot_trade(quote=quote("KRW-BTC",t,"buy"),qty=D(1),signal_ts=t-1,decision_ts=t+D(".001"),base_asset="BTC")
r._save_state(p,a,m)
res=r.run_once(p,now_utc=now,orderbook_fetcher=fail,fx_fetcher=fx,hourly_fetcher=lambda s:[])
print("all_fail",res["status"],res["valuation_quote_error"],res["nav_krw_rounded"],res["recorded_slots"])
a2,m2=r._load_state(p)
print("errors",[(e["type"],e.get("phase"),e.get("deferred_slots")) for e in a2.events if e["type"]=="QUOTE_FETCH_ERROR"])
now2=now+timedelta(minutes=15);t2=D(str(now2.timestamp()))
res=r.run_once(p,now_utc=now2,orderbook_fetcher=lambda syms,side:[quote(s,t2,side,price=200,version="fresh") for s in syms],fx_fetcher=fx,hourly_fetcher=lambda s:[])
a3,m3=r._load_state(p)
print("recovery",res["recorded_slots"],[(e.get("kind"),e.get("ref_ts"),e.get("nav_krw"),e.get("fx_status")) for e in a3.events if e["type"]=="SNAPSHOT"])
now=r.ACTIVE_ROUND.end_kst-timedelta(minutes=30);t=D(str(now.timestamp()));p=P();a,m=r._load_state(p)
a.execute_spot_trade(quote=quote("KRW-BTC",t-2,"buy"),qty=D(1),signal_ts=t-3,decision_ts=t-1,base_asset="BTC")
m["positions"]["KRW-BTC"]={"entry_price":"100","peak_price":"100","opened_ts":str(t-3),"qty":"1"}
r._save_state(p,a,m)
ob=lambda syms,side:[quote(s,t+D(".1"),side,version="exit") for s in syms]
old=r._record_valuation_slot
def stop(**kw):raise SystemExit("crash")
r._record_valuation_slot=lambda *a,**k:stop(**k)
try:r._execute_strategy_cycle(a,m,now_utc=now,now_ts=t,orderbook_fetcher=ob,hourly_fetcher=lambda s:[],fx_fetcher=fx,state_path=p)
except SystemExit:pass
finally:r._record_valuation_slot=old
b,m2=r._load_state(p)
print("after_fill_crash",[(e["type"],e.get("side"),e.get("kind")) for e in b.events],m2["positions"],m2["post_fill_seq"])
print("restart_actions",r._execute_strategy_cycle(b,m2,now_utc=now,now_ts=t,orderbook_fetcher=ob,hourly_fetcher=lambda s:[],fx_fetcher=fx,state_path=p))
