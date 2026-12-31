import json
from datetime import datetime,timedelta
from unittest.mock import patch
import jeuni_main as j
T=datetime.fromisoformat('2027-01-10T09:00:00+09:00')
F=1400
def trial(n):
    st=j.new_state("2027-01-03T09:00:00+09:00",T.isoformat());st['status']='finished';st['end_equity']=4900000;st['mdd_pct']=2
    st['pending_funding']=[{'asset':'BTC','side':'long','contracts':10,'ctVal':1,'from':(T-timedelta(hours=3)).isoformat(),'to':T.isoformat(),'fx':F,'end_equity':4900000}]
    h=[{'fundingTime':str(int((T-timedelta(hours=i)).timestamp()*1000)),'realizedRate':'0.001'} for i in range(n)]
    ev=[];cash=st['cash']['okx']
    def get(url):
        if 'funding-rate-history' in url:return {'data':h}
        if 'history-mark-price-candles' in url:return {'data':[[x['fundingTime'],'100','100','100','100','1'] for x in h]}
        raise AssertionError("network prohibited")
    with patch.object(j,"get",side_effect=get),patch.object(j,"log_event",side_effect=lambda e:ev.append(e)):
        j.settle_pending_funding(st);j.settle_pending_funding(st)
    rows=[e for e in ev if e.get("kind")=="end_settled"]
    return {"funding_count":len([e for e in ev if e.get("type")=="funding"]),"cash_debit":cash-st["cash"]["okx"],"end_rows":[(e["equity"],round(e["drawdown_pct"],6)) for e in rows],"state_end_equity":st["end_equity"],"mdd":round(st["mdd_pct"],6)}
out=[]
for n in (1,2):
    a=trial(n);expected_equity=4900000-1400*n;expected_dd=round((5000000-expected_equity)/5000000*100,6)
    out.append({"name":f"end_settled_{n}_fundings","expected":{"funding_count":n,"cash_debit":1400*n,"last_equity":expected_equity,"mdd":expected_dd},"actual":a,"status":"PASS" if a["funding_count"]==n and a["cash_debit"]==1400*n and a["end_rows"][-1]==(expected_equity,expected_dd) and a["mdd"]==expected_dd else "FAIL"})
print(json.dumps(out,indent=2))
