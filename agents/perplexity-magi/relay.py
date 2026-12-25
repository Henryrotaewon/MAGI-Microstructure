#!/usr/bin/env python3
"""Run one arena cycle every quarter hour for the lifetime of one Actions job.

GitHub's cron is delayed or dropped often, so the job keeps time itself and the
workflow dispatches a successor when it ends. Trading logic stays in run.py;
writing the ledger stays in runner.one_cycle.
"""
import argparse
import subprocess
import time
from datetime import datetime, timezone

import runner

INTERVAL = 15 * 60
ARENA_END = datetime(2026, 12, 31, 16, 11, tzinfo=timezone.utc)  # start + 7 days


def refresh_code():
    """Pick up strategy changes pushed to main without waiting for a new job."""
    r = runner.sh("git fetch -q --depth 1 origin main && git reset -q --hard FETCH_HEAD",
                  cwd=runner.HERE)
    if r.returncode != 0:
        runner.log(f"code refresh failed, keeping current code: {r.stderr.strip()[:200]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--minutes", type=float, default=330)
    args = ap.parse_args()
    deadline = time.time() + args.minutes * 60
    while time.time() < ARENA_END.timestamp():
        try:
            refresh_code()
            runner.one_cycle(args.workdir)
        except Exception as e:
            runner.log(f"cycle error: {e}")
        next_slot = (time.time() // INTERVAL + 1) * INTERVAL + 5
        if next_slot > deadline:
            # Wait out the job's share so a successor starts near the next slot.
            time.sleep(max(0, deadline - time.time()))
            return
        time.sleep(next_slot - time.time())
    runner.log("arena window closed")


if __name__ == "__main__":
    main()
