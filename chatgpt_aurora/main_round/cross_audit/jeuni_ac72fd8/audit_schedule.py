import ast, pathlib, json
from datetime import datetime, timedelta
source=pathlib.Path("jeuni_main.py").read_text()
tree=ast.parse(source)
funcs=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ("step","record_equity")]
def run(t,already=False):
    start=datetime.fromisoformat("2027-01-03T"+t+"+09:00")
    trace=[]
    def log(e):
        if e["type"]=="equity_snapshot":trace.append("snapshot:"+e["kind"])
        elif e["type"]=="eval_missing":trace.append("missing:"+str(e["missing"]))
    def action(a):
        def f(*args,**kw):trace.append(a);return False
        return f
    def nav(st,fx):trace.append("valuation");return 4900000.
    ns=dict(now=lambda:start,usdt_krw=lambda **kw:1345.,usdt_krw_eval=lambda **kw:(1345.,"original"),
        START_KRW=5000000.,settle_pending_funding=action("settle_pending"),process_transfers=action("transfers"),
        buy_initial_inventory=action("initial_buy"),manage_lev=action("risk"),try_arb_pair=action("arb"),
        maybe_open_lev=action("new_lev"),INV_ASSETS=[],ARB_PAIRS=[("a","b")],equity=nav,log_event=log)
    exec(compile(ast.Module(body=funcs,type_ignores=[]),"jeuni_main.py","exec"),ns)
    st=dict(trades=0,start_snapshot_done=True,inventory_bought=False,lev=None,peak_equity=5000000.,mdd_pct=0.,
        equity_curve=[],last_hourly_snapshot=start.strftime("%Y-%m-%dT%H") if already or start.minute>=2 else "prior",
        last_0730_snapshot=start.date().isoformat() if already else None)
    ns["step"](st)
    return trace,st["mdd_pct"]
cases=[("09:00:00","hourly",True),("09:01:59","hourly",True),("09:02:00",None,False),("07:30:00","daily_0730",True),("07:31:59","daily_0730",True),("07:32:00","late",False)]
results=[]
for t,kind,early in cases:
    tr,mdd=run(t); idx=tr.index("transfers")
    actual=tr.index("valuation")<idx
    assert actual==early,(t,tr)
    if kind:
        assert tr.count("snapshot:"+kind)==1,(t,tr)
        assert (tr.index("snapshot:"+kind)<idx)==early,(t,tr)
        assert mdd==2.,(t,mdd)
    results.append(dict(time=t,early_eval=actual,kind=kind,trace=tr,mdd_pct=mdd,pass_=True))
for t in ("09:00:30","07:30:30"):
    tr,mdd=run(t,True)
    assert not any(x.startswith("snapshot:") for x in tr)
    results.append(dict(time=t,duplicate=False,trace=tr,pass_=True))
print(json.dumps(results,ensure_ascii=False,indent=2))
