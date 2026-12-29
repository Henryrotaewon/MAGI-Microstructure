"""Confirmed Dec 29 host rules, separated from immutable arithmetic fixtures.

PAPER only; not an order route or authorization to trade any transfer corridor.
The official v3 synthetic transfer input keeps its supplied 600s duration.
"""
from datetime import timedelta
from durable_spot import DurableSpotBook, timestamp
from preflight import D, dec, require
from readiness_v2 import aware

HOST_TRANSFER_DURATION = timedelta(minutes=15)
HOST_RULES = "https://app.notion.com/p/4441dd2a90778165a3e8ed35bfd69d78"
HOST_CIRCULATION = "https://app.notion.com/p/4441dd2a90778148a25ae4397cb4d651"

def check_transfer_policy(params, at):
    """Fail closed unless source withdrawal, destination deposit and actual fee
    have recorded evidence for the same asset/network/direction. 15m is a host
    simulation constant, not a measured transfer or verified network route."""
    evidence = params.get("evidence")
    require(isinstance(evidence,dict),"route and fee evidence required")
    require(evidence.get("src")==params["src"] and evidence.get("dest")==params["dest"]
            and evidence.get("asset")==params["asset"] and evidence.get("network")==params["network"],
            "route evidence mismatch")
    require(params["enabled"] is True and evidence.get("withdrawal_enabled") is True
            and evidence.get("deposit_enabled") is True,"route disabled")
    require(all(isinstance(evidence.get(x),str) and evidence[x].strip()
                for x in ("withdrawal_ref","deposit_ref","fee_ref","checked_at")),
            "network or fee proof missing")
    require(timestamp(evidence["checked_at"])<=at,"future evidence")
    require("fee_asset" in evidence and "fee_qty" in evidence and
            evidence["fee_asset"]==params["asset"] and
            dec(evidence["fee_qty"])==dec(params["fee"]),"actual source fee mismatch")
    require(timestamp(params["arrival"])==at+HOST_TRANSFER_DURATION,"host transfer must lock 15 minutes")
    return True

class HostTransferBook(DurableSpotBook):
    """Isolated domestic PAPER candidate only; existing fixtures unchanged."""
    def _apply(self,book,command,params,at):
        if command=="transfer":
            check_transfer_policy(params,at)
        return super()._apply(book,command,params,at)

    def transfer_confirmed(self,id,transfer_id,src,dest,asset,qty,fee,at,*,network,evidence):
        at=aware(at)
        return self.transfer(id,transfer_id,src,dest,asset,qty,fee,at,
                             at+HOST_TRANSFER_DURATION,network=network,evidence=evidence,enabled=True)

def audit_required(previous_cumulative_pct,current_cumulative_pct,*,goal_reached=False,round_end=False):
    """No daily rotation: >15 percentage-point daily change, goal or final
    round settlement remains auditable. Pending NAV is not a fabricated return."""
    if goal_reached or round_end:
        return True
    require(previous_cumulative_pct is not None and current_cumulative_pct is not None,
            "unverified valuation; audit decision pending")
    return abs(dec(current_cumulative_pct)-dec(previous_cumulative_pct))>D("15")
