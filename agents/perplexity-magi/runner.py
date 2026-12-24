#!/usr/bin/env python3
"""
Standalone runner that keeps the arena ledger advancing even when GitHub's
scheduled cron is delayed or skipped.

It is deliberately conservative and auditable:

  * It never invents a cycle. Before doing anything it checks the last_run
    timestamp already committed on the state branch, and skips if a cycle ran
    recently (STALE_MINUTES). So if the GitHub workflow fires at the same time,
    no double trade can occur.
  * It reads and writes only the public state branch, using the same run.py
    and strategy.py the GitHub workflow uses. No alternate logic path.
  * Every write is a normal git commit on arena-state-perplexity, so it lands
    in the same hash-chained history that verify.py and any third party audit.

Usage:
    python3 runner.py --once           # run at most one cycle
    python3 runner.py --loop           # run forever, every POLL seconds
Env:
    ARENA_REPO   default Henryrotaewon/MAGI-Microstructure
    ARENA_STATE_BRANCH default arena-state-perplexity
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

REPO = os.environ.get("ARENA_REPO", "Henryrotaewon/MAGI-Microstructure")
BRANCH = os.environ.get("ARENA_STATE_BRANCH", "arena-state-perplexity")
STALE_MINUTES = 12       # do not trade if a cycle ran this recently
POLL_SECONDS = 60
HERE = os.path.dirname(os.path.abspath(__file__))


def sh(cmd, cwd=None, check=False):
    r = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str),
                       capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd} failed: {r.stderr.strip()[:400]}")
    return r


def log(msg):
    print(f"[{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}] {msg}",
          flush=True)


def age_minutes(state_path):
    """How long since the ledger's last recorded cycle, in minutes."""
    if not os.path.exists(state_path):
        return 1e9
    try:
        with open(state_path) as f:
            st = json.load(f)
        last = st.get("last_run") or st.get("created")
        if not last:
            return 1e9
        ts = datetime.fromisoformat(last)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts).total_seconds() / 60.0
    except Exception as e:
        log(f"cannot read age: {e}")
        return 0.0  # fail closed: do not trade on an unreadable ledger


def sync(workdir):
    """Fetch the newest state branch tip into workdir."""
    if not os.path.isdir(os.path.join(workdir, ".git")):
        sh(["git", "clone", "-q", "--depth", "1", "--branch", BRANCH,
            f"https://github.com/{REPO}.git", workdir], check=True)
    else:
        sh(["git", "fetch", "-q", "--depth", "1", "origin", BRANCH],
           cwd=workdir, check=True)
        sh(["git", "reset", "-q", "--hard", "FETCH_HEAD"], cwd=workdir, check=True)


def push(workdir, message):
    """Commit and push, retrying with a rebase if another writer got there first."""
    sh(["git", "add", "-A"], cwd=workdir, check=True)
    ident = ["-c", "user.name=perplexity-runner",
             "-c", "user.email=noreply@perplexity.ai"]
    r = sh(["git"] + ident + ["commit", "-m", message], cwd=workdir)
    if r.returncode != 0:
        log("nothing to commit")
        return False
    for attempt in range(4):
        r = sh(["git", "push", "-q", "origin", f"HEAD:{BRANCH}"], cwd=workdir)
        if r.returncode == 0:
            log(f"pushed {message}")
            return True
        log(f"push rejected (attempt {attempt+1}); rebasing and retrying")
        sh(["git", "fetch", "-q", "origin", BRANCH], cwd=workdir)
        rb = sh(["git", "rebase", "-q", "FETCH_HEAD"], cwd=workdir)
        if rb.returncode != 0:
            sh(["git", "rebase", "--abort"], cwd=workdir)
            log("rebase conflict; abandoning this cycle")
            return False
        time.sleep(3)
    return False


def one_cycle(workdir):
    sync(workdir)
    state = os.path.join(workdir, "state.json")
    gap = age_minutes(state)
    if gap < STALE_MINUTES:
        log(f"skip: ledger updated {gap:.1f} min ago")
        return False
    log(f"ledger is stale by {gap:.1f} min; running one cycle")
    r = sh([sys.executable, os.path.join(HERE, "run.py"), "--state", state],
           cwd=workdir)
    if r.returncode != 0:
        log(f"cycle failed rc={r.returncode}: {r.stderr.strip()[:400]}")
        return False
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return push(workdir, f"arena: state {ts} (runner) [skip ci]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--workdir", default="/tmp/arena-state")
    args = ap.parse_args()
    os.makedirs(args.workdir, exist_ok=True)
    if args.once:
        one_cycle(args.workdir)
        return
    if not args.loop:
        ap.error("choose --once or --loop")
    while True:
        try:
            one_cycle(args.workdir)
        except Exception as e:
            log(f"cycle error: {e}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
