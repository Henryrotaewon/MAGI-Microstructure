import overseas as o
from math import isclose

now = 1800000000
sig = [dict(market="KRW-X",bar="b",momentum=True)]
q = dict(instId="X-USDT-SWAP",bidPx="100",askPx="100.2",ts=now*1000,bidSz=5,askSz=4)
book = o.quotes("OKX",dict(data=[q]),now)
assert not o.quotes("OKX",dict(data=[q]),now+60)
assert not o.quotes("OKX",dict(data=[dict(q,askPx="99")]),now)
hist = []
for _ in range(2): o.update(hist,"OKX",book,sig,now)
assert len(hist)==1
o.update(hist,"Gate",book,[],now+3600)
assert "status" not in hist[0]
end = dict(X=dict(bid=98,ask=99,ts=now+3600))
o.update(hist,"OKX",end,[],now+3600)
assert isclose(hist[0]["stress_before_funding"],0.00801)
o.update(hist,"Gate",book,sig,now)
o.update(hist,"Gate",{},[],now+4600)
assert hist[-1]["status"]=="missing"
print("PASS")
