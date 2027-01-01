"""Candidate-only adapter for original Upbit trend strategy on unified portfolio.
The original strategy, threshold, sizing and spot fee calculator are reused;
foreign cash/collateral is explicitly excluded from spot inventory and sizing.
No production activation; no strategy changes to the approved bot.
"""
import json
from datetime import timedelta,timezone,datetime
from decimal import ROUND_DOWN
from preflight import D,ZERO,require,dec
from durable_spot import timestamp
from readiness_v2 import canonical
from dot_public_capture import book as public_book
from dot_integrated_shadow import Strategy,MODEL,SIGNAL_DUE,read,read_candles,digest,quantity_for_cash
from dot_portfolio_migration import PortfolioMigration

class SpotBridge:
    def __init__(self,p):
        require(isinstance(p,PortfolioMigration),"candidate portfolio only")
        self.p=p;self.journal=p.j;self.window=p.window;self.archive=p.archive
    def _locked(self):return self.p.lease()
    def _rebuild(self,head=None):
        b,e,pending,final,ids,rows=self.p._runtime_replay(head)
        return b,ids,set(self.p._slots),pending,list(rows)
    def replay(self,head=None):return self.p.replay(head)
    def fill(self,id,*,execution,books,fx,quantity,side,signal,observed,reason,expected_head=None,valuation_policy=None,risk_reduction=False):
        require(execution in books and fx is None,"same domestic execution/FX invariant")
        return self.p.submit(id,"portfolio_spot_fill",dict(book=execution,qty=quantity,side=side,signal=signal,reason=reason,risk_reduction=risk_reduction),observed,expected=expected_head)
    def reduce_available(self,id,*,execution,signal,observed,reason,expected_head,quantity=None):
        with self._locked():
            b,_,_,_,rows=self._rebuild(expected_head);q=public_book(self.archive,execution,signal,observed)
            require(q.venue=="upbit" and q.symbol!="USDT/KRW","domestic risk reduction only")
            held=b.balance("upbit",q.symbol.split("/")[0]);target=held if quantity is None else min(held,dec(quantity,positive=True))
            prior=b.depth.current.get((q.venue,q.symbol,q.product))
            used=prior[1] if prior and prior[0].update_id==q.update_id else {}
            budget=sum(max(ZERO,z*D(".10")-used.get(("sell",price),ZERO)) for price,z in q.bids)
            amount=min(target,budget).quantize(D(".00000001"),rounding=ROUND_DOWN)
            require(amount>ZERO and b.depth.plan(q,"sell",amount,observed,signal)[2]>=D(5000),"no executable domestic reduction")
            anchor=rows[-1]["hash"]
        return self.fill(id,execution=execution,books=[execution],fx=None,quantity=amount,side="sell",signal=signal,observed=observed,reason=reason,expected_head=anchor,risk_reduction=True)

class PortfolioSpotStrategy(Strategy):
    def __init__(self,runner,**kw):
        super().__init__(SpotBridge(runner),**kw)
        self.folder=self.root/"portfolio_spot_intents";self.folder.mkdir(exist_ok=True)
        self.candle_root=self.root/"portfolio_spot_candles";self.candle_root.mkdir(exist_ok=True)
        self.exit_folder=self.root/"portfolio_spot_exits";self.exit_folder.mkdir(exist_ok=True)
    def inventory(self):
        with self.r._locked():
            b,ids,slots,_,rows=self.r._rebuild()
            held=[(a,q) for (v,a),q in b.balances.items() if v=="upbit" and a not in ("KRW","USDT") and q>ZERO]
            require(len(held)<=1,"unchanged domestic strategy supports one holding")
            pos=None
            if held:
                a,qty=held[0];r=next((json.loads(x) for x in reversed(b.rows) if json.loads(x)["kind"]=="spot_fill" and json.loads(x)["data"]["side"]=="buy" and json.loads(x)["data"]["symbol"]==a+"/KRW"),None)
                require(r,"holding lacks original spot entry evidence")
                d=r["data"];pos=dict(market="KRW-"+a,qty=qty,entry=dec(d["gross"])/dec(d["quantity"]),opened=timestamp(r["at"]),buy_sequence=r["sequence"])
            return dict(head=rows[-1]["hash"],pos=pos,cash=b.balance("upbit","KRW"),ids=ids,slots=slots)
    def verify_intents(self,head,*,runtime=False):
        # Original prefix is validated separately by original pinned verifier
        # before migration; the combined economic replay checks each new event.
        with self.r._locked():
            if runtime:_,_,_,_,rows=self.r._rebuild(head)
            else:rows=list(self.r.p._replay(head)[-1])
        states={};buys={};last=None
        for r in rows:
            p=r["body"]["payload"];o=p.get("output",{});cmd=p["command"]
            if cmd=="genesis":last=p["state"]
            elif cmd=="fill":last=o["state"]
            elif cmd=="portfolio_attach":last=o["spot"]
            elif cmd.startswith("portfolio_"):
                # Transfer or collateral events change spendable KRW; every
                # event that carries a state advances the spot view.
                candidate=o.get("state",o)
                if isinstance(candidate,dict) and isinstance(candidate.get("spot"),dict):last=candidate["spot"]
            if cmd in ("fill","portfolio_spot_fill"):
                require(last is not None,"new fill missing spot state")
                r0=last["last_row"]
                if r0["data"]["side"]=="buy" and r0["data"]["symbol"]!="USDT/KRW":buys[r0["sequence"]]=r0
            states[r["hash"]]=(last,dict(buys))
        intents={};exits={}
        for file in sorted(self.folder.glob("*.json")):
            d=read(file);cut=datetime.fromisoformat(d["cutoff"]);sig=timestamp(d["signal"])
            require(file==self.identify(cut) and d["model"]==MODEL and cut<=sig<=cut+SIGNAL_DUE and d["observed_head"] in states,"invalid spot intent identity")
            st,prior=states[d["observed_head"]]
            bal={(v,a):dec(q) for v,a,q in st["balances"]}
            held=[a for (v,a),q in bal.items() if v=="upbit" and a not in ("KRW","USDT") and q>ZERO]
            require(len(held)<=1 and bal.get(("upbit","KRW"),ZERO)==dec(d["cash"]),"spot account view mismatch")
            pos=None
            if held:
                r=next((r for _,r in sorted(prior.items(),reverse=True) if r["data"]["symbol"]==held[0]+"/KRW"),None)
                require(r,"missing spot buy")
                v=r["data"];pos=("KRW-"+held[0],dec(v["gross"])/dec(v["quantity"]),max(0,int((cut-timestamp(r["at"]))/timedelta(hours=1))))
            require(canonical(pos)==canonical(d["inventory"]),"spot holding mismatch")
            require(self.decision(MODEL,read_candles(self.candle_root,d["candles"],cut,sig),pos)==(d["action"],d["market"]),"spot signal mismatch")
            intents[digest(d)]=d
        for file in sorted(self.exit_folder.glob("*.json")):
            d=read(file);n=d["buy_sequence"];r=buys.get(n);require(file.name==str(n)+".json" and r,"missing spot exit anchor")
            q=r["data"];entry=dec(q["gross"])/dec(q["quantity"]);sig=timestamp(d["signal"])
            require(d["market"]=="KRW-"+q["symbol"].split("/")[0] and sig>=timestamp(r["at"]),"wrong exit identity")
            if d["kind"]=="hourly_trend":
                a=intents.get(d["intent"]);require(a and a["action"]=="exit" and a["market"]==d["market"],"hourly exit absent")
            elif d["kind"]=="end_flatten":require(self.r.window.ends-timedelta(minutes=2)<=sig<self.r.window.ends,"end exit timing")
            else:
                require(d["kind"] in ("protective_stop","protective_take"),"unknown exit")
                ev=d["intent"];book=public_book(self.r.archive,ev["trigger_book"],timestamp(ev["trigger_signal"]),sig)
                price=book.bids[0][0]
                require(book.symbol==q["symbol"] and price==dec(ev["trigger_bid"]) and entry==dec(ev["threshold_entry"]),"trigger evidence mismatch")
                require(price<=entry*D(".98") if d["kind"]=="protective_stop" else price>=entry*D("1.04"),"trigger threshold")
            exits[digest(d)]=d
        n=0
        for r in rows:
            p=r["body"]["payload"]
            if p["command"]!="portfolio_spot_fill":continue
            i=p["inputs"];e=p["output"]["state"]["spot"]["last_row"]["data"]
            if getattr(self.r.p,"pilot_enabled",False) and i["reason"].startswith(("pilot-spot:","pilot-spot-exit:")):
                # OKXPortfolio._extension independently replays the fixed
                # pilot decision, market/size/quote and matching position.
                n+=1;continue
            k,h=i["reason"].split(":",1)
            if k=="trend-intent":
                d=intents.get(h);require(d and d["action"]=="entry" and p["id"]=="entry:"+h and e["side"]=="buy" and d["market"]=="KRW-"+e["symbol"].split("/")[0] and timestamp(d["signal"])==timestamp(i["signal"]),"spot entry intent mismatch")
                q=public_book(self.r.archive,i["book"],timestamp(i["signal"]),timestamp(r["body"]["at"]))
                from dot_integrated_shadow import POSITION_CAP
                require(dec(i["qty"])==quantity_for_cash(q,dec(d["cash"])*POSITION_CAP),"unchanged spot sizing discrepancy")
            else:
                d=exits.get(h);require(k=="durable-exit" and d and i["side"]=="sell" and d["market"]=="KRW-"+e["symbol"].split("/")[0] and timestamp(i["signal"])>=timestamp(d["signal"]) and i.get("risk_reduction"),"spot exit evidence mismatch")
            n+=1
        if not runtime:self.r.replay(head)
        return dict(decisions=len(intents),exit_intents=len(exits),fills=n,score_eligible=False)
