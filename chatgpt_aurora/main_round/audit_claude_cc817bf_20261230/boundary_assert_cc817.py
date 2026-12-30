import json, tempfile, sys, types
from pathlib import Path
sys.modules['strategy']=types.ModuleType('strategy')
sys.modules['strategy'].params=lambda cfg: {'name':'audit_fixture'}
import audit_assessment_schedule as a
from core import ms
with tempfile.TemporaryDirectory() as d:
    for seconds in (4.9,5.0,5.1,90,120):
        p=Path(d)/str(seconds);b,m=a.make(p,a.CFG['rounds'][0]);a.opened(b,a.T+1000)
        x=a.T+60*a.M;m.t=x+int(seconds*1000);b.desk.done[x]=a.FX(x);b.due_points(m.t)
        rows=a.rows(p,'marks.jsonl')[1:];assert rows[0]['basis']=='매시 정각'
        if seconds<=5: assert rows[0]['equity_krw'] is not None and rows[0]['at_kst']==a.iso(x)
        else: assert rows[0]['equity_krw'] is None and rows[1]['basis']=='늦은 평가' and rows[1]['at_kst']==a.iso(m.t)
        print(json.dumps({'delay_s':seconds,'nominal_NAV':rows[0]['equity_krw'],'late_NAV':rows[-1]['equity_krw'],'passed':True}))
    p=Path(d)/'end';b,m=a.make(p,a.CFG['rounds'][0]);a.opened(b,a.T+1000);end=ms(a.CFG['rounds'][0]['end_kst']);b.m['marked']=end-30*a.M;m.t=end+3*a.M;b.desk.done[end]=a.FX(end);b.due_points(m.t)
    rows=a.rows(p,'marks.jsonl'); r=[x for x in rows if x['basis']=='라운드 종료'][0]; assert r['equity_krw'] is None and b.m['unconfirmed'] and b.m['closed']
    print(json.dumps({'missed_end_NAV':r['equity_krw'],'unconfirmed':bool(b.m['unconfirmed']),'late_observation':rows[-1]['at_kst'],'passed':True}))
