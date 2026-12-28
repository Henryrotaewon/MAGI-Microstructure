"""Restart-safe isolated domestic-spot fixture runner; NEVER a production runner.

Every accepted command includes full inputs and independently recomputable output.
No external API calls, exchange credentials, production imports or score activation.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
import fcntl
import json

from preflight import D, ZERO, EXTRA, SEED_KRW, PaperLedger, Quote, require, dec
from readiness_v2 import CandidateJournal, MinuteFX, aware, canonical, common_fee, nav_snapshots

VENUES = ("upbit", "bithumb")


def timestamp(s):
    return aware(datetime.fromisoformat(s))


def quote_from(data):
    return Quote(data["venue"], data["symbol"], data["product"], data["update_id"],
                 timestamp(data["venue_at"]), timestamp(data["receipt"]),
                 tuple((dec(p), dec(q)) for p, q in data["bids"]),
                 tuple((dec(p), dec(q)) for p, q in data["asks"]))


def fx_from(data):
    return MinuteFX(data["venue"], dec(data["rate"]), timestamp(data["candle_open"]),
                    timestamp(data["received_at"]), data["evidence"], data.get("primary_failure_evidence", ""))


def normalize(data):
    return json.loads(canonical(data))


def state(book):
    return normalize({"balances": [[v,a,q] for (v,a),q in sorted(book.balances.items())],
                      "pending": list(book.pending.values()),
                      "paper_event_count": len(book.rows),
                      "last_row": json.loads(book.rows[-1]) if book.rows else None})


def executable_nav(book, quotes, at):
    """Conservative hypothetical liquidation, using remaining 10% book budget.
    Locked coins valued at destination once; this is an explicit fixture assumption.
    If no sufficient usable depth, NAV is unverified (no fabricated price).
    """
    quotes = {(q.venue, q.symbol): q for q in quotes}
    holdings = dict(book.balances)
    for t in book.pending.values():
        key = (t["dest"], t["asset"])
        holdings[key] = holdings.get(key, ZERO) + t["amount"]
    nav = ZERO
    for (venue, asset), quantity in holdings.items():
        if quantity == 0:
            continue
        require(quantity > 0 and venue in VENUES, "invalid inventory")
        if asset == "KRW":
            nav += quantity
            continue
        q = quotes.get((venue, f"{asset}/KRW"))
        require(q is not None, "valuation quote missing")
        # For a valuation the hypothetical signal is immediately before receipt.
        plan = book.depth.plan(q, "sell", quantity, at, q.receipt-timedelta(microseconds=1))
        gross = plan[2]
        nav += gross*(1-common_fee(venue,"spot","KRW").rate-EXTRA)
    return nav


class DurableSpotBook:
    """Whole-command replay under a process lock, fsync before acceptance.

    Replays on each operation (O(n)); maintained as small self-test candidate,
    not suitable for high-frequency production until checkpointing is validated.
    Journal is never edited and input ID collisions fail closed. External head
    anchoring is still needed to detect intentional tail truncation.
    """
    def __init__(self, path, window, allocations=None):
        self.journal = CandidateJournal(path,window)
        self.window = window
        self.lock_path = Path(str(path)+".lock")
        with self._locked():
            if not self.journal.path.exists():
                allocation = allocations if allocations is not None else {"upbit":SEED_KRW}
                book = self._genesis(allocation)
                self.journal.append(window.starts,"snapshot",normalize({
                    "id":"genesis","command":"genesis","allocations":allocation,"output":state(book)
                }))
            else:
                _, _, initial, _ = self._rebuild()
                if allocations is not None:
                    require(normalize(allocations)==initial,"cannot reset initial allocation")

    @contextmanager
    def _locked(self):
        with self.lock_path.open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            yield

    @staticmethod
    def _genesis(allocation):
        require(set(allocation)<=set(VENUES) and bool(allocation),"unsupported initial venue")
        amounts={v:dec(a) for v,a in allocation.items()}
        require(all(a>=0 for a in amounts.values()) and sum(amounts.values(),ZERO)==SEED_KRW,
                "exactly 5M total cash required")
        book=PaperLedger()
        book.balances={(v,"KRW"):a for v,a in amounts.items()}
        return book

    def _apply(self, book, command, params, at):
        require(self.window.starts<=at<=self.window.ends,"outside round")
        if command!="valuation":
            require(at<self.window.ends,"trade at/after end")
        if command=="spot":
            q=quote_from(params["quote"])
            require(q.venue in VENUES and q.symbol.endswith("/KRW") and q.product=="spot","domestic spot only")
            fee=common_fee(q.venue,"spot","KRW")
            book.spot(q,params["side"],dec(params["qty"]),fee,at,
                      timestamp(params["signal"]),reason=params["reason"])
        elif command=="transfer":
            require(params["src"] in VENUES and params["dest"] in VENUES,"unsupported transfer")
            book.transfer(params["transfer_id"],params["src"],params["dest"],params["asset"],
                          dec(params["qty"]),dec(params["fee"]),at,timestamp(params["arrival"]),
                          network=params["network"],evidence=params["evidence"],enabled=params["enabled"])
        elif command=="arrival":
            book.arrive(params["transfer_id"],at,evidence=params["evidence"])
        elif command=="valuation":
            kind=params["kind"]
            require(kind in ("start","hourly","daily","post_fill","end"),"invalid snapshot kind")
            if kind=="start": require(at==self.window.starts,"invalid start time")
            if kind=="end": require(at==self.window.ends,"invalid end time")
            if kind=="hourly":
                require(self.window.starts<at<self.window.ends and
                        at==at.replace(minute=0,second=0,microsecond=0),"invalid hourly time")
            if kind=="daily":
                require(self.window.starts<at<self.window.ends and
                        (at.hour,at.minute,at.second,at.microsecond)==(7,30,0,0),"invalid daily time")
            if kind=="post_fill":
                require(bool(book.rows) and json.loads(book.rows[-1])["kind"]=="spot_fill"
                        and timestamp(json.loads(book.rows[-1])["at"])==at,"post-fill snapshot must match fill")
            fx=fx_from(params["fx"]).validate(at)
            quotes=[quote_from(q) for q in params["quotes"]]
            require(len({(q.venue,q.symbol) for q in quotes})==len(quotes),"duplicate valuation quote")
            return normalize({"nav_krw":executable_nav(book,quotes,at),"fx_krw_usdt":fx,"kind":params["kind"]})
        else:
            require(False,"unknown command")
        return state(book)

    def _rebuild(self, expected_head=None):
        rows=self.journal.replay(expected_head=expected_head)
        require(bool(rows),"empty journal")
        first=rows[0]["body"]
        p=first["payload"]
        require(first["kind"]=="snapshot" and p["id"]=="genesis" and p["command"]=="genesis"
                and timestamp(first["at"])==self.window.starts,"invalid genesis")
        book=self._genesis(p["allocations"])
        require(state(book)==p["output"],"genesis state mismatch")
        ids={"genesis"}
        for r in rows[1:]:
            body=r["body"]; p=r["body"]["payload"]
            require(p["id"] and p["id"] not in ids,"duplicate command ID")
            ids.add(p["id"])
            expected_kind={"spot":"trade","transfer":"transfer","arrival":"transfer","valuation":"snapshot"}
            require(expected_kind.get(p["command"])==body["kind"],"event kind mismatch")
            output=self._apply(book,p["command"],p["params"],timestamp(body["at"]))
            require(output==p["output"],"ledger state replay discrepancy")
        return book,ids,first["payload"]["allocations"],rows

    def submit(self, id, command, params, at):
        at=aware(at)
        params=normalize(params)
        with self._locked():
            book,ids,_,_=self._rebuild()
            require(isinstance(id,str) and bool(id) and id not in ids,"duplicate command ID")
            output=self._apply(book,command,params,at)
            kind={"spot":"trade","transfer":"transfer","arrival":"transfer","valuation":"snapshot"}[command]
            head=self.journal.append(at,kind,{"id":id,"command":command,"params":params,"output":output})
            return output,head

    def spot(self,id,quote,side,qty,at,signal,reason="fixture"):
        return self.submit(id,"spot",{"quote":vars(quote),"side":side,"qty":dec(qty),
                                     "signal":signal,"reason":reason},at)

    def transfer(self,id,transfer_id,src,dest,asset,qty,fee,at,arrival,*,network,evidence,enabled):
        return self.submit(id,"transfer",{"transfer_id":transfer_id,"src":src,"dest":dest,"asset":asset,
               "qty":dec(qty),"fee":dec(fee),"arrival":arrival,"network":network,"evidence":evidence,
               "enabled":enabled},at)

    def arrive(self,id,transfer_id,at,*,evidence):
        return self.submit(id,"arrival",{"transfer_id":transfer_id,"evidence":evidence},at)

    def snapshot(self,id,kind,at,quotes,fx):
        require(kind in ("start","hourly","daily","post_fill","end"),"invalid snapshot kind")
        return self.submit(id,"valuation",{"kind":kind,"quotes":[vars(q) for q in quotes],"fx":vars(fx)},at)

    def replay(self,expected_head=None):
        with self._locked():
            book,_,_,rows=self._rebuild(expected_head)
            return state(book),rows[-1]["hash"]

    def mdd(self,complete=False):
        """Every fill must have a corresponding post-fill snapshot; no silent gaps."""
        with self._locked():
            _,_,_,rows=self._rebuild()
            obs=[]; fills=[]
            for row in rows:
                b=row["body"];p=b["payload"]; at=timestamp(b["at"])
                if p["command"]=="spot":
                    fills.append(at)
                elif p["command"]=="valuation":
                    out=p["output"]
                    obs.append((at,out["kind"],dec(out["nav_krw"]),dec(out["fx_krw_usdt"])))
            return nav_snapshots(self.window,obs,complete=complete,fills=fills)
