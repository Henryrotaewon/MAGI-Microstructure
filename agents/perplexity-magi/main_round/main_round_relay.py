#!/usr/bin/env python3
"""Self-chaining relay runner for Perplexity MAGI Main Rounds 1, 2, and 3.

Mirrors the preliminary round's `relay.py` pattern because GitHub Actions cron
triggers can be delayed or dropped:
- One long job runs a cycle every 15 minutes (default 900s), aligned right after
  each slot boundary (+5s) so :00 HOURLY, 07:30 DAILY_0730, and 09:00
  ROUND_END_0900 snapshots are captured promptly.
- Before `round_spec.start_kst`, the job waits without trading or writing any
  ledger file.
- After every cycle (even if Python raises an exception), any modified ledger
  file is committed and pushed to the round's dedicated state branch.
- One failing cycle never stops subsequent cycles.
- Overlapping jobs are serialized by Actions `concurrency` and deduplicated by
  syncing the state branch before each cycle plus `recorded_slots` checks.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from .main_round_runner import (
    SETTLEMENT_GRACE_HOURS,
    _state_filename_for_round,
    get_round_spec,
    run_once,
)
from .rules import KST

DEFAULT_INTERVAL_SECONDS = 15 * 60
DEFAULT_MINUTES = 330.0
DEFAULT_BRANCHES = {
    1: "main-round-state-perplexity",
    2: "main-round-2-state-perplexity",
    3: "main-round-3-state-perplexity",
}


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


def sh(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)


def sync_state_branch(workdir: Path, branch: str) -> None:
    """Pull latest remote state if branch exists remotely (avoids duplicate writes)."""
    ls = sh(["git", "ls-remote", "--exit-code", "--heads", "origin", branch], workdir)
    if ls.returncode != 0:
        return
    fetch = sh(["git", "fetch", "origin", branch], workdir)
    if fetch.returncode != 0:
        log(f"state fetch failed (continuing with local): {fetch.stderr.strip()[:200]}")
        return
    status = sh(["git", "status", "--porcelain"], workdir)
    if status.stdout.strip():
        log("state worktree has local changes; skipping rebase pull before cycle")
        return
    pull = sh(["git", "pull", "--rebase", "origin", branch], workdir)
    if pull.returncode != 0:
        sh(["git", "rebase", "--abort"], workdir)
        log(f"state pull --rebase failed (continuing with local): {pull.stderr.strip()[:200]}")


def commit_and_push_state(
    workdir: Path,
    branch: str,
    ledger_filename: str,
    *,
    commit_label: str,
    dry_run: bool = False,
) -> bool:
    """Commit and push the ledger file if modified. Returns True if a commit was created."""
    ledger_path = workdir / ledger_filename
    if not ledger_path.exists():
        return False

    status = sh(["git", "status", "--porcelain", "--", ledger_filename], workdir)
    if status.returncode != 0:
        log(f"git status failed: {status.stderr.strip()[:200]}")
        return False
    if not status.stdout.strip():
        return False

    if dry_run:
        log(f"dry-run: would commit {ledger_filename} ({commit_label})")
        return True

    sh(["git", "config", "user.name", "perplexity-magi-bot"], workdir)
    sh(["git", "config", "user.email", "noreply@perplexity.ai"], workdir)
    add = sh(["git", "add", "--", ledger_filename], workdir)
    if add.returncode != 0:
        log(f"git add failed: {add.stderr.strip()[:200]}")
        return False

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    commit = sh(["git", "commit", "-m", f"{commit_label} {ts}"], workdir)
    if commit.returncode != 0:
        log(f"git commit failed: {commit.stderr.strip()[:200]}")
        return False

    push = sh(["git", "push", "origin", f"HEAD:{branch}"], workdir)
    if push.returncode != 0:
        log(f"initial push failed, retrying after pull --rebase: {push.stderr.strip()[:200]}")
        sh(["git", "pull", "--rebase", "origin", branch], workdir)
        push2 = sh(["git", "push", "origin", f"HEAD:{branch}"], workdir)
        if push2.returncode != 0:
            log(f"push retry failed: {push2.stderr.strip()[:200]}")
            return False
    log(f"committed and pushed {ledger_filename} to {branch}")
    return True


def run_relay_loop(
    *,
    workdir: Path,
    round_number: int,
    branch: str,
    ledger_filename: str,
    minutes: float,
    interval_seconds: int,
    max_cycles: int | None = None,
    allow_outside_window: bool = False,
    dry_run_git: bool = False,
    commit_label: str | None = None,
    cycle_fn: Any = None,
    sleep_fn: Any = time.sleep,
) -> dict[str, Any]:
    """Run repeated cycles until deadline, grace end, or max_cycles."""
    round_spec = get_round_spec(round_number)
    grace_end = round_spec.end_kst + timedelta(hours=SETTLEMENT_GRACE_HOURS)
    label = commit_label or f"main-round-{round_number}: ledger snapshot"
    deadline = time.time() + minutes * 60.0
    cycles_executed = 0
    cycle_errors = 0
    commits_pushed = 0

    _run = cycle_fn or (
        lambda wd: run_once(
            wd,
            round_spec=round_spec,
            allow_outside_window=allow_outside_window,
            ledger_filename=ledger_filename,
        )
    )

    while True:
        now_utc = datetime.now(timezone.utc)
        now_kst = now_utc.astimezone(KST)

        if not allow_outside_window and now_kst >= grace_end:
            log(f"Round {round_number} window closed at {grace_end.isoformat()}")
            break

        if not allow_outside_window and now_kst < round_spec.start_kst:
            remaining_to_start = (round_spec.start_kst - now_kst).total_seconds()
            log(
                f"WAITING_BEFORE_START round={round_number} now_kst={now_kst.isoformat()} "
                f"start_kst={round_spec.start_kst.isoformat()} wait_s={int(remaining_to_start)}"
            )
            next_slot = (time.time() // interval_seconds + 1) * interval_seconds + 5
            wait_s = min(remaining_to_start + 5, next_slot - time.time())
            if time.time() + wait_s > deadline:
                sleep_fn(max(0.0, deadline - time.time()))
                break
            sleep_fn(max(1.0, wait_s))
            continue

        # Inside active window (or allow_outside_window for isolated test)
        cycles_executed += 1
        cycle_failed = False
        if not dry_run_git:
            sync_state_branch(workdir, branch)

        try:
            res = _run(workdir)
            log(f"cycle={cycles_executed} result={json.dumps(res, ensure_ascii=False)}")
        except Exception as exc:
            cycle_failed = True
            cycle_errors += 1
            log(f"cycle={cycles_executed} ERROR={type(exc).__name__}:{exc}")

        pushed = commit_and_push_state(
            workdir,
            branch,
            ledger_filename,
            commit_label=f"{label} (cycle {cycles_executed}{', after error' if cycle_failed else ''})",
            dry_run=dry_run_git,
        )
        if pushed:
            commits_pushed += 1

        if max_cycles is not None and cycles_executed >= max_cycles:
            break

        next_slot = (time.time() // interval_seconds + 1) * interval_seconds + 5
        if next_slot > deadline:
            sleep_fn(max(0.0, deadline - time.time()))
            break
        sleep_fn(max(0.0, next_slot - time.time()))

    return {
        "round": round_number,
        "branch": branch,
        "ledger_filename": ledger_filename,
        "cycles_executed": cycles_executed,
        "cycle_errors": cycle_errors,
        "commits_pushed": commits_pushed,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Perplexity MAGI Main Round self-chaining relay.")
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--round", type=int, choices=[1, 2, 3], default=1)
    ap.add_argument("--branch", default=None)
    ap.add_argument("--ledger-file", default=None)
    ap.add_argument("--minutes", type=float, default=DEFAULT_MINUTES)
    ap.add_argument("--interval-seconds", type=int, default=DEFAULT_INTERVAL_SECONDS)
    ap.add_argument("--max-cycles", type=int, default=None)
    ap.add_argument("--allow-outside-window", action="store_true")
    ap.add_argument("--commit-label", default=None)
    ap.add_argument("--commit-only", action="store_true", help="Commit & push any modified ledger and exit.")
    args = ap.parse_args()

    workdir = Path(args.workdir)
    branch = args.branch or DEFAULT_BRANCHES[args.round]
    ledger_filename = args.ledger_file or _state_filename_for_round(args.round)
    label = args.commit_label or f"main-round-{args.round}: ledger snapshot"

    if args.commit_only:
        pushed = commit_and_push_state(workdir, branch, ledger_filename, commit_label=label)
        print(json.dumps({"commit_only": True, "branch": branch, "ledger_file": ledger_filename, "pushed": pushed}))
        return

    summary = run_relay_loop(
        workdir=workdir,
        round_number=args.round,
        branch=branch,
        ledger_filename=ledger_filename,
        minutes=args.minutes,
        interval_seconds=args.interval_seconds,
        max_cycles=args.max_cycles,
        allow_outside_window=args.allow_outside_window,
        commit_label=label,
    )
    print(json.dumps(summary, ensure_ascii=False))
    sys.exit(0)


if __name__ == "__main__":
    main()
