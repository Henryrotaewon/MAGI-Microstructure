"""Candidate single-ledger, clock-driven KRW-spot PAPER supervisor.
No order API, no account, no official score. Existing trend research only.
Nominal slots, FX and strategy/risk acquisition run in independent workers.
"""
import argparse,fcntl,json,os,tempfile,time,threading
from pathlib import Path
from datetime import datetime,timedelta,timezone
from hashlib import sha256
from preflight import Blocked,D,ZERO,require,dec
from readiness_v2 import canonical,RoundWindow
from durable_spot import timestamp
from dot_spot_runtime import CapturedSpot,OBSERVATION_LAG
from dot_slot_scheduler import PriorValuationShadowScheduler,REHEARSAL,validate_window
from dot_fx_1251 import POLICY
from dot_public_capture import Archive,capture_public,book as public_book
from dot_forward_probe import capture_candles,read_candles,quantity_for_cash
from dot_strategy_replay import signal as trend_signal,POSITION_CAP
from dot_shadow_supervisor import init
from round_entrypoint import verify_shadow

MODEL="trend"
SIGNAL_DUE=timedelta(seconds=75)  # internal new-risk opportunity expires, not a valuation tolerance
INTENT_MAX=timedelta(seconds=30)
RISK_INTERVAL=5
def now():return datetime.now(timezone.utc)
def digest(v):return sha256(canonical(v).encode()).hexdigest()

def atomic(p,obj):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);raw=(canonical(obj)+"\n").encode()
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as f:
            tmp=f.name;f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p);tmp=None
        fd=os.open(p.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if tmp is not None:os.unlink(tmp)
def read(p):
    return json.loads(Path(p).read_text())

class GapAwareScheduler(PriorValuationShadowScheduler):
    """Keep collecting later real slots while explicitly preserving missed marks."""
    def run_next(self,max_wait=180,*,expected_head=None):
        with self.lease():
            slots,pending,head,markets=self.inspect()
            if expected_head is not None:require(head==expected_head,"external head mismatch")
            remaining=[s for s in self.runner.due(self.window.ends) if s not in slots]
            if not remaining:return dict(complete=not pending,head=head,pending_count=len(pending),score_eligible=False)
            kind,slot=remaining[0];at=self.clock()
            if at<slot:return dict(next_slot=slot,head=head,score_eligible=False)
            id="slot:"+kind+":"+slot.isoformat()
            refs=[]
            if kind=="start" and at>slot+OBSERVATION_LAG and self.runner.gate:
                mark,h=self.runner.snapshot(id,kind,slot,at,signal=slot-timedelta(microseconds=1),
                    books=[],fx=None,valuation_policy=POLICY,expected_head=head,late_open_cash=True)
                return dict(mark=mark,head=h,score_eligible=False)
            try:
                require(at<=slot+OBSERVATION_LAG,"missed book acquisition deadline")
                for market in markets:
                    timeout=(slot+OBSERVATION_LAG-self.clock()).total_seconds()
                    require(timeout>0,"missed book acquisition deadline")
                    refs.append(self.capture(self.runner.archive,"upbit","book",market,timeout=min(4,timeout)))
                at=self.clock()
                mark,h=self.runner.snapshot(id,kind,slot,at,signal=slot-timedelta(microseconds=1),
                    books=refs,fx=None,valuation_policy=POLICY,expected_head=head)
                return dict(mark=mark,head=h,score_eligible=False)
            except Blocked as e:
                if self.clock()<=slot+OBSERVATION_LAG or "anchor mismatch" in str(e):raise
                require(kind!="start","opening observation missed; no economic activation")
                # A contemporaneous attempted capture remains in raw/archive. No
                # late quotes are used as the scheduled price or MDD point.
                mark,h=self.runner.missed_slot(id,kind,slot,self.clock(),str(e)+"; raw="+",".join(refs),expected_head=head)
                return dict(missed=mark,head=h,score_eligible=False)

class Strategy:
    """Persist immutable decision evidence before requesting any execution book."""
    def __init__(self,runner,*,clock=now,candles=capture_candles,decision=trend_signal,capture=capture_public,allow_entry=lambda:True):
        self.r=runner;self.root=runner.journal.path.parent;self.clock=clock
        self.candles=candles;self.decision=decision;self.capture=capture;self.allow_entry=allow_entry
        self.folder=self.root/"strategy_intents";self.folder.mkdir(exist_ok=True)
        self.candle_root=self.root/"strategy_candles";self.candle_root.mkdir(exist_ok=True)
        self.exit_folder=self.root/"exit_intents";self.exit_folder.mkdir(exist_ok=True)
        self.scratch=Archive(self.root/"risk_scratch");self.last_risk=None;self.last_tick=None
    def inventory(self):
        with self.r._locked():
            b,ids,slots,_,rows=self.r._rebuild()
            held=[(asset,qty) for (v,asset),qty in b.balances.items() if asset!="KRW" and qty>ZERO]
            require(len(held)<=1,"strategy supports one KRW holding")
            pos=None
            if held:
                a,qty=held[0]
                buy=next((json.loads(x) for x in reversed(b.rows) if json.loads(x)["kind"]=="spot_fill"
                    and json.loads(x)["data"]["side"]=="buy" and json.loads(x)["data"]["symbol"]==a+"/KRW"),None)
                require(buy is not None,"holding lacks buy evidence")
                d=buy["data"];pos=dict(market="KRW-"+a,qty=qty,entry=dec(d["gross"])/dec(d["quantity"]),
                    opened=timestamp(buy["at"]),buy_sequence=buy["sequence"])
            return dict(head=rows[-1]["hash"],pos=pos,cash=b.balance("upbit","KRW"),ids=ids,slots=slots)
    def identify(self,cutoff):
        return self.folder/(cutoff.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+".json")
    def exit_file(self,p):return self.exit_folder/(str(p["buy_sequence"])+".json")
    def record_exit(self,pos,kind,at,intent=None):
        # Preserve every exit intent through later positions; do not rewrite.
        path=self.exit_file(pos);obj=dict(market=pos["market"],buy_sequence=pos["buy_sequence"],kind=kind,signal=at,intent=intent)
        if path.exists():return read(path)
        atomic(path,obj);return read(path)
    def exit_tick(self,inv):
        p=inv["pos"]
        if not p:return None
        t=self.clock();w=self.r.window
        if t>=w.ends:return None
        path=self.exit_file(p);intent=read(path) if path.exists() else None
        if not intent and t>=w.ends-timedelta(minutes=2):intent=self.record_exit(p,"end_flatten",t)
        if not intent:
            # Observe a fresh book for the fixed protective thresholds. Nontrade
            # observations are ephemeral; every triggered quote is copied into
            # the durable archive and referenced by the pre-execution intent.
            trigger=self.capture(self.scratch,"upbit","book",p["market"],timeout=4)
            observed=self.clock()
            q=public_book(self.scratch,trigger,t,observed)
            price=q.bids[0][0]
            if price<=p["entry"]*D(".98") or price>=p["entry"]*D("1.04"):
                durable=self.r.archive.save(self.scratch.read(trigger))
                intent=self.record_exit(p,"protective_stop" if price<=p["entry"]*D(".98") else "protective_take",observed,
                    dict(trigger_book=durable,trigger_signal=t,threshold_entry=p["entry"],trigger_bid=price))
            # The scratch archive has no economic record; durable evidence was
            # copied first when applicable.
            (self.scratch.path/(trigger[7:]+".json")).unlink(missing_ok=True)
        if not intent:return None
        # A different post-trigger quote is obtained for execution itself.
        s=self.clock();ref=self.capture(self.r.archive,"upbit","book",p["market"],timeout=4);at=self.clock()
        key="reduce:"+digest(dict(buy=p["buy_sequence"],ref=ref))
        latest=self.inventory()
        require(latest["pos"] and latest["pos"]["buy_sequence"]==p["buy_sequence"],"risk inventory changed")
        return self.r.reduce_available(key,execution=ref,signal=s,observed=at,
            reason="durable-exit:"+digest(intent),expected_head=latest["head"])
    def hourly(self,inv,cutoff):
        p=inv["pos"];at=self.clock();file=self.identify(cutoff)
        if file.exists():
            obj=read(file);require(timestamp(obj["cutoff"])==cutoff,"intent cutoff mismatch")
            if obj["action"]=="exit" and p and obj["market"]==p["market"]:
                self.record_exit(p,"hourly_trend",timestamp(obj["signal"]),digest(obj))
                return None
            if obj["action"]!="entry" or p or "entry:"+digest(obj) in inv["ids"]:return None
            if at>timestamp(obj["signal"])+INTENT_MAX:return None
        else:
            if at>cutoff+SIGNAL_DUE:return None
            refs=self.candles(self.candle_root,cutoff);s=self.clock()
            require(s<=cutoff+SIGNAL_DUE,"hourly signal opportunity expired")
            hist=read_candles(self.candle_root,refs,cutoff,s)
            pos=(p["market"],p["entry"],max(0,int((cutoff-p["opened"])/timedelta(hours=1)))) if p else None
            action,m=self.decision(MODEL,hist,pos)
            obj=dict(model=MODEL,cutoff=cutoff,signal=s,candles=refs,action=action,market=m,
                     inventory=pos,cash=inv["cash"],observed_head=inv["head"],score_eligible=False)
            atomic(file,obj);obj=read(file)
        if obj["action"]=="exit" and p:
            self.record_exit(p,"hourly_trend",timestamp(obj["signal"]),digest(obj));return None
        if obj["action"]!="entry" or p or not self.allow_entry():return None
        require(obj["market"] in ("KRW-BTC","KRW-ETH","KRW-SOL"),"unverified market")
        s=timestamp(obj["signal"]);ref=self.capture(self.r.archive,"upbit","book",obj["market"],timeout=4);at=self.clock()
        require(at<=s+INTENT_MAX,"signal expired before execution")
        q=public_book(self.r.archive,ref,s,at)
        latest=self.inventory()
        require(not latest["pos"] and latest["cash"]==dec(obj["cash"]),"economic inventory changed after signal")
        require(self.allow_entry(),"remote checkpoint unavailable before entry")
        qty=quantity_for_cash(q,latest["cash"]*POSITION_CAP)
        return self.r.fill("entry:"+digest(obj),execution=ref,books=[ref],fx=None,quantity=qty,side="buy",
            signal=s,observed=at,reason="trend-intent:"+digest(obj),expected_head=latest["head"],valuation_policy=POLICY)
    def verify_intents(self,head):
        """Recompute signal from immutable public candles and replayed predecessor.
        Existing ledger replay checks every executed raw book and amount."""
        with self.r._locked():
            _,_,_,_,rows=self.r._rebuild(head)
        states={};last=None;buys={}
        for row in rows:
            p=row["body"]["payload"];o=p.get("output",{})
            if p["command"]=="genesis":last=p["state"]
            elif p["command"]=="fill":
                last=o["state"];r=last["last_row"]
                if r["data"]["side"]=="buy":
                    buys[r["sequence"]]=r
            states[row["hash"]]=(last,dict(buys))
        intents={}
        for file in sorted(self.folder.glob("*.json")):
            d=read(file)
            # The original URL encodes the exact request timezone representation.
            # Preserve it for evidence replay; compare time instants separately.
            cut=datetime.fromisoformat(d["cutoff"]);sig=timestamp(d["signal"])
            require(cut.utcoffset() is not None,"intent cutoff timezone missing")
            require(file==self.identify(cut) and d["model"]==MODEL and cut<=sig<=cut+SIGNAL_DUE,"invalid strategy intent time/model")
            require(d["observed_head"] in states,"intent anchor missing")
            st,prior_buys=states[d["observed_head"]]
            bal={(v,a):dec(q) for v,a,q in st["balances"]};held=[a for (v,a),q in bal.items() if a!="KRW" and q>ZERO]
            require(len(held)<=1 and bal.get(("upbit","KRW"),ZERO)==dec(d["cash"]),"intent cash/holding mismatch")
            position=None
            if held:
                r=next((r for _,r in sorted(prior_buys.items(),reverse=True) if r["data"]["symbol"]==held[0]+"/KRW"),None)
                require(r is not None,"intent missing position entry")
                q=r["data"];position=("KRW-"+held[0],dec(q["gross"])/dec(q["quantity"]),max(0,int((cut-timestamp(r["at"]))/timedelta(hours=1))))
            require(canonical(position)==canonical(d["inventory"]),"intent position mismatch")
            history=read_candles(self.candle_root,d["candles"],cut,sig)
            require(self.decision(MODEL,history,position)==(d["action"],d["market"]),"strategy decision mismatch")
            intents[digest(d)]=d
        exits={}
        for file in sorted(self.exit_folder.glob("*.json")):
            d=read(file);n=d["buy_sequence"];require(file.name==str(n)+".json" and n in buys,"exit anchor missing")
            r=buys[n];q=r["data"];entry=dec(q["gross"])/dec(q["quantity"]);s=timestamp(d["signal"])
            require(d["market"]=="KRW-"+q["symbol"].split("/")[0] and s>=timestamp(r["at"]),"exit product/time mismatch")
            if d["kind"]=="hourly_trend":
                a=intents.get(d["intent"]);require(a and a["action"]=="exit" and a["market"]==d["market"],"hourly exit evidence missing")
            elif d["kind"]=="end_flatten":
                require(self.r.window.ends-timedelta(minutes=2)<=s<self.r.window.ends,"end exit timing mismatch")
            else:
                require(d["kind"] in ("protective_stop","protective_take"),"unknown risk basis")
                evidence=d["intent"];q=public_book(self.r.archive,evidence["trigger_book"],timestamp(evidence["trigger_signal"]),s)
                price=q.bids[0][0]
                require(q.symbol==d["market"].removeprefix("KRW-")+"/KRW" and price==dec(evidence["trigger_bid"]) and entry==dec(evidence["threshold_entry"]),"risk evidence mismatch")
                require(price<=entry*D(".98") if d["kind"]=="protective_stop" else price>=entry*D("1.04"),"risk threshold mismatch")
            exits[digest(d)]=d
        count=0
        for row in rows:
            p=row["body"]["payload"]
            if p["command"]!="fill":continue
            i=p["inputs"];reason=i["reason"];e=p["output"]["state"]["last_row"]["data"]
            k,h=reason.split(":",1)
            if k=="trend-intent":
                d=intents.get(h)
                require(d and d["action"]=="entry" and p["id"]=="entry:"+h and e["side"]=="buy" and
                    d["market"]=="KRW-"+e["symbol"].split("/")[0] and timestamp(d["signal"])==timestamp(i["signal"]),
                    "entry intent mismatch")
                b=public_book(self.r.archive,i["execution"],timestamp(i["signal"]),timestamp(row["body"]["at"]))
                require(dec(i["quantity"])==quantity_for_cash(b,dec(d["cash"])*POSITION_CAP),"entry quantity mismatch")
            else:
                d=exits.get(h);require(k=="durable-exit" and d and i["side"]=="sell" and
                    d["market"]=="KRW-"+e["symbol"].split("/")[0] and timestamp(i["signal"])>=timestamp(d["signal"]) and
                    p["output"].get("risk_reduction"),"exit intent mismatch")
            count+=1
        self.r.replay(head)
        return dict(decisions=len(intents),exit_intents=len(exits),fills=count,head=head,score_eligible=False)

    def tick(self):
        t=self.clock();w=self.r.window
        if self.last_tick is not None and t-self.last_tick<timedelta(seconds=RISK_INTERVAL):return None
        self.last_tick=t;inv=self.inventory()
        if t<w.starts or t>=w.ends or ("start",w.starts) not in inv["slots"]:return None
        # Risk reduction takes precedence over signal capture.
        if inv["pos"]:
            if self.last_risk is None or t-self.last_risk>=timedelta(seconds=RISK_INTERVAL):
                self.last_risk=t
                got=self.exit_tick(inv)
                if got:return got
            if self.exit_file(inv["pos"]).exists():return None
        if t>=w.ends-timedelta(minutes=2):return None
        cutoff=t.replace(minute=0,second=0,microsecond=0)
        if cutoff<w.starts or (("start" if cutoff==w.starts else "hourly",cutoff) not in inv["slots"]):return None
        return self.hourly(inv,cutoff)

class Controller:
    def __init__(self,root,window,anchor,*,clock=now,capture=capture_public,checkout=None,branch=None,gate=None):
        validate_window(window,gate);self.root=Path(root);self.clock=clock
        self.scheduler=GapAwareScheduler(root,window,clock=clock,capture=capture,allow_one_holding=True,gate=gate)
        self.publisher=None;self.remote_safe=threading.Event();self.remote_result=None
        self.checkout=checkout;self.branch=branch
        if checkout is None:self.remote_safe.set()
        self.strategy=Strategy(self.scheduler.runner,clock=clock,capture=capture,allow_entry=self.remote_safe.is_set)
        self.anchor=anchor;self.stop=threading.Event();self.lock=threading.Lock();self.failures=[];self.next_slot=None
    def log(self,kind,**info):
        with self.lock:
            with (self.root/"controller_events.jsonl").open("a") as f:
                f.write(canonical(dict(at=self.clock(),kind=kind,score_eligible=False,**info))+"\n");f.flush();os.fsync(f.fileno())
    def task(self,name,fn,interval):
        while not self.stop.is_set():
            try:
                if name=="slot" and self.next_slot and self.clock()<self.next_slot:
                    self.stop.wait(min(interval,max(.01,(self.next_slot-self.clock()).total_seconds())));continue
                result=fn()
                if name=="slot" and result:
                    self.next_slot=result.get("next_slot")
                    if result.get("complete"):self.next_slot=self.scheduler.window.ends+timedelta(days=1)
                if result and (name!="slot" or any(k in result for k in ("mark","missed"))):
                    self.log(name,result=result)
            except Blocked as e:self.log(name+"_blocked",reason=str(e))
            except Exception as e:
                self.failures.append(name+":"+type(e).__name__+":"+str(e));self.log(name+"_error",reason=self.failures[-1])
            self.stop.wait(interval)
    def checkpoint(self):
        if self.checkout is None:return None
        self.remote_safe.clear()
        if self.publisher is None:
            from dot_remote_checkpoint import Publisher
            self.publisher=Publisher(self.checkout,self.branch,self.root.parent,self.scheduler.runner)
        out=self.publisher.checkpoint();self.remote_result=out;self.remote_safe.set()
        return out
    def run(self,seconds):
        require(0<seconds<=21600,"bounded rehearsal only")
        with (self.root/"integrated.lock").open("a") as f:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.scheduler.runner.replay(self.anchor)
            self.log("start",anchor=self.anchor)
            tasks=[("slot",self.scheduler.run_next,.15),("fx",self.scheduler.poll_once,2),("strategy",self.strategy.tick,1)]
            if self.checkout is not None:
                tasks.append(("checkpoint",self.checkpoint,15))
            workers=[threading.Thread(target=self.task,args=a,daemon=True) for a in tasks]
            for th in workers:th.start()
            self.stop.wait(seconds);self.stop.set()
            for th in workers:th.join(80)
            require(not any(th.is_alive() for th in workers),"worker incomplete; no checkpoint")
            state,h=self.scheduler.runner.replay()
            if self.checkout is not None:
                final=self.checkpoint()
                require(final["journal_head"]==h,"checkpoint handoff anchor mismatch")
            verification=self.strategy.verify_intents(h)
            slots,_,_,_=self.scheduler.inspect()
            out=dict(score_eligible=False,mode="integrated_shadow",head=h,state=state,
                     errors=self.failures,intent_verification=verification,remote_checkpoint=self.remote_result,
                     rank_mdd=self.scheduler.runner.host_rank_mdd() if slots else None)
            self.log("stop",summary=out);return out

def main():
    p=argparse.ArgumentParser(description=__doc__);sp=p.add_subparsers(dest="mode",required=True)
    x=sp.add_parser("init");x.add_argument("root");x.add_argument("--start",required=True);x.add_argument("--end",required=True)
    x=sp.add_parser("run");x.add_argument("root");x.add_argument("--window",required=True);x.add_argument("--expected-head",required=True);x.add_argument("--seconds",type=float,required=True);x.add_argument("--state-checkout");x.add_argument("--state-branch")
    a=p.parse_args()
    if a.mode=="init":out=init(a.root,timestamp(a.start),timestamp(a.end))
    else:
        d=read(a.window);w=RoundWindow(d["number"],timestamp(d["starts"]),timestamp(d["ends"]),d["approval_ref"])
        out=Controller(a.root,w,a.expected_head,checkout=a.state_checkout,branch=a.state_branch).run(a.seconds)
    print(canonical(out))
if __name__=="__main__":main()
