import json
from unittest.mock import patch
from datetime import datetime
import jeuni_main as j
T=datetime.fromisoformat('2027-01-03T10:10:00+09:00')
s=j.new_state('2027-01-03T09:00:00+09:00','2027-01-10T09:00:00+09:00')
s['last_hourly_snapshot']=T.strftime('%Y-%m-%dT%H')
e=[]
with patch.object(j,'now',return_value=T),patch.object(j,'log_event',side_effect=lambda x:e.append(x)),patch.object(j,'get',side_effect=AssertionError('network prohibited')):
 s['cash']['upbit']-=200000
 j.record_equity(s,1400)
 a=s['mdd_pct']
 s['cash']['upbit']+=100000
 j.record_equity(s,1400,kind='fill')
 b=s['mdd_pct']
print(json.dumps({'name':'unrecorded_cycle_not_MDD_then_real_fill','expected':[0.0,2.0],'actual':[a,b],'status':'PASS' if [a,b]==[0,2] else 'FAIL','events':e},indent=2))
