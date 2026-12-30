"""Independent MDD and restart tests on actual target package, no strategy."""
import json,sys,types,tempfile
from pathlib import Path
from decimal import Decimal as D
sys.modules['strategy']=types.ModuleType('strategy')
from target import main_round_runner as r, ledger as l
def emit(k,v):print(json.dumps({k:v},ensure_ascii=False,default=str))
b=l.AppendOnlyLedger();b.init_cash('upbit_krw',D('5000000'))
b.record_snapshot(kind='START',ref_ts=D(0),nav_krw=D(5000000))
pro=b.record_snapshot(kind='HOURLY',ref_ts=D(3600),nav_krw=D(4900000),fx_status='PROVISIONAL')
m=l.compute_ranking_mdd([x for x in b.events if x['type']=='SNAPSHOT'])
emit('provisional_mdd',dict(expected_pct=2,actual_pct=m['max_drawdown_pct'],row_drawdown_pct=pro['drawdown_pct'],status=pro['fx_status']))
with tempfile.TemporaryDirectory() as t:
 p=Path(t)
 for n in (1,2,3):
  path=p/r._state_filename_for_round(n);b,meta=r._load_state(path,round_spec=r.get_round_spec(n));r._save_state(path,b,meta)
 emit('separate_rounds',[(n,json.loads((p/r._state_filename_for_round(n)).read_text())['balances'],json.loads((p/r._state_filename_for_round(n)).read_text())['meta']['round']) for n in (1,2,3)])
 # Integrity failure: chain matches events but tampered balances are blindly reloaded.
 path=p/r._state_filename_for_round(1);doc=json.loads(path.read_text());doc['balances']['upbit_krw']['KRW']='6000000';path.write_text(json.dumps(doc));b,meta=r._load_state(path)
 emit('tampered_balance_loaded',dict(expected='reject or replay 5000000',actual=b.balances['upbit_krw']['KRW'],events_count=len(b.events),valid_event_chain=doc['hash_chain_check']))
