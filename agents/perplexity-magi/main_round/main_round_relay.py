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
HANDOFF_BOUNDARY_GUARD_SECONDS = 300  # Wait through :00 or 07:30 boundary if handoff is within 5m
MAX_HANDOFF_EXTENSION_SECONDS = 360  # Cap extra hold at 6m (well inside 25m timeout buffer)
DEFAULT_BRANCHES = {
    1: "main-round-state-perplexity",
    2: "main-round-2-state-perplexity",
    3: "main-round-3-state-perplexity",
}


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


DEFAULT_GIT_TIMEOUT_S = 30


def sh(cmd: list[str], cwd: Path, *, timeout: int = DEFAULT_GIT_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return subprocess.CompletedProcess(
            cmd,
            returncode=124,
            stdout=out,
            stderr=f"command_timeout_after_{timeout}s",
        )


def _local_head(workdir: Path) -> str | None:
    res = sh(["git", "rev-parse", "HEAD"], workdir)
    if res.returncode != 0:
        return None
    sha = res.stdout.strip()
    return sha or None


def _remote_branch_head(workdir: Path, branch: str) -> tuple[str | None, bool, str | None]:
    """Return (remote_sha_or_none, query_ok, error_reason).

    Uses `git ls-remote --exit-code --heads origin <branch>`:
    - rc 0: branch exists, SHA returned
    - rc 2: branch does not exist yet (valid for first run)
    - other rc: transport/auth/timeout error
    """
    ls = sh(["git", "ls-remote", "--exit-code", "--heads", "origin", branch], workdir)
    if ls.returncode == 0:
        first = ls.stdout.strip().splitlines()
        if first:
            sha = first[0].split()[0].strip()
            return sha or None, True, None
        return None, False, "ls_remote_empty_output"
    if ls.returncode == 2:
        return None, True, None
    return None, False, f"ls_remote_failed:{ls.stderr.strip()[:200]}"


def sync_state_branch(workdir: Path, branch: str) -> dict[str, Any]:
    """Sync latest remote state before trading.

    Returns `{ok, remote_exists, remote_head, local_head, reason}`.
    Callers MUST NOT execute new trades when `ok` is False.
    """
    remote_head, query_ok, err = _remote_branch_head(workdir, branch)
    if not query_ok:
        log(f"state sync check failed (blocking trade cycle): {err}")
        return {
            "ok": False,
            "remote_exists": False,
            "remote_head": None,
            "local_head": _local_head(workdir),
            "reason": err,
        }
    if remote_head is None:
        return {
            "ok": True,
            "remote_exists": False,
            "remote_head": None,
            "local_head": _local_head(workdir),
            "reason": None,
        }

    fetch = sh(["git", "fetch", "origin", branch], workdir)
    if fetch.returncode != 0:
        reason = f"fetch_failed:{fetch.stderr.strip()[:200]}"
        log(f"state fetch failed (blocking trade cycle): {reason}")
        return {
            "ok": False,
            "remote_exists": True,
            "remote_head": remote_head,
            "local_head": _local_head(workdir),
            "reason": reason,
        }

    local_head = _local_head(workdir)
    status = sh(["git", "status", "--porcelain"], workdir)
    if status.returncode != 0:
        reason = f"status_failed:{status.stderr.strip()[:200]}"
        log(f"state status check failed (blocking trade cycle): {reason}")
        return {
            "ok": False,
            "remote_exists": True,
            "remote_head": remote_head,
            "local_head": local_head,
            "reason": reason,
        }
    if status.stdout.strip():
        log("state worktree has local changes; blocking trade cycle until pushed/reconciled")
        return {
            "ok": False,
            "remote_exists": True,
            "remote_head": remote_head,
            "local_head": local_head,
            "reason": "local_dirty_worktree_before_sync",
        }

    if local_head is not None and local_head == remote_head:
        return {
            "ok": True,
            "remote_exists": True,
            "remote_head": remote_head,
            "local_head": local_head,
            "reason": None,
        }

    pull = sh(["git", "pull", "--rebase", "origin", branch], workdir)
    if pull.returncode != 0:
        sh(["git", "rebase", "--abort"], workdir)
        reason = f"pull_rebase_failed:{pull.stderr.strip()[:200]}"
        log(f"state pull --rebase failed (blocking trade cycle): {reason}")
        return {
            "ok": False,
            "remote_exists": True,
            "remote_head": remote_head,
            "local_head": _local_head(workdir),
            "reason": reason,
        }

    return {
        "ok": True,
        "remote_exists": True,
        "remote_head": remote_head,
        "local_head": _local_head(workdir),
        "reason": None,
    }


def commit_and_push_state(
    workdir: Path,
    branch: str,
    ledger_filename: str,
    *,
    commit_label: str,
    dry_run: bool = False,
) -> bool:
    """Commit dirty ledger changes AND push any unpushed local commits.

    Verifies remote HEAD readback equals local HEAD before returning True.
    Returns False if commit, push, or remote verification fails.
    """
    ledger_path = workdir / ledger_filename
    if not ledger_path.exists():
        # No ledger created yet (e.g. waiting before start)
        return True

    status = sh(["git", "status", "--porcelain", "--", ledger_filename], workdir)
    if status.returncode != 0:
        log(f"git status failed: {status.stderr.strip()[:200]}")
        return False
    is_dirty = bool(status.stdout.strip())

    if dry_run:
        if is_dirty:
            log(f"dry-run: would commit {ledger_filename} ({commit_label})")
        return True

    if is_dirty:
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

    local_head = _local_head(workdir)
    if local_head is None:
        log("git rev-parse HEAD failed")
        return False

    # Check remote HEAD even when worktree is clean (catches previously unpushed commits!)
    remote_head, query_ok, err = _remote_branch_head(workdir, branch)
    if not query_ok:
        log(f"remote head check failed: {err}")
        return False
    if remote_head == local_head:
        return True

    push = sh(["git", "push", "origin", f"HEAD:{branch}"], workdir)
    if push.returncode != 0:
        log(f"initial push failed, retrying after pull --rebase: {push.stderr.strip()[:200]}")
        pull = sh(["git", "pull", "--rebase", "origin", branch], workdir)
        if pull.returncode != 0:
            sh(["git", "rebase", "--abort"], workdir)
            log(f"pull --rebase during push retry failed: {pull.stderr.strip()[:200]}")
            return False
        local_head = _local_head(workdir)
        if local_head is None:
            log("git rev-parse HEAD failed after rebase")
            return False
        push2 = sh(["git", "push", "origin", f"HEAD:{branch}"], workdir)
        if push2.returncode != 0:
            log(f"push retry failed: {push2.stderr.strip()[:200]}")
            return False

    # Remote readback verification: confirm remote HEAD equals local HEAD
    verified_head, verify_ok, verify_err = _remote_branch_head(workdir, branch)
    if not verify_ok or verified_head != local_head:
        log(
            f"remote readback verification FAILED: expected={local_head} "
            f"remote={verified_head} err={verify_err}"
        )
        return False

    log(f"committed/pushed and verified {ledger_filename} on {branch} at {verified_head[:12]}")
    return True


def _should_extend_for_eval_boundary(
    next_slot_epoch: float,
    deadline_epoch: float,
    *,
    guard_seconds: int = HANDOFF_BOUNDARY_GUARD_SECONDS,
    max_extension_seconds: int = MAX_HANDOFF_EXTENSION_SECONDS,
) -> bool:
    """Return True if next_slot is a mandatory :00 or 07:30 KST boundary just past deadline.

    Prevents a relay job from exiting right before an evaluation boundary where
    successor startup latency (~75s) would otherwise miss the +30s grace window.
    """
    overshoot = next_slot_epoch - deadline_epoch
    if overshoot <= 0 or overshoot > min(guard_seconds, max_extension_seconds):
        return False
    slot_kst = datetime.fromtimestamp(next_slot_epoch, tz=timezone.utc).astimezone(KST)
    # Hourly boundary (:00) or daily valuation boundary (07:30 KST)
    return slot_kst.minute == 0 or (slot_kst.hour == 7 and slot_kst.minute == 30)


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
    sync_blocked_cycles = 0
    commits_pushed = 0
    push_failures = 0
    last_push_ok = True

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
        sync_ok = True
        if not dry_run_git:
            sync_res = sync_state_branch(workdir, branch)
            sync_ok = bool(sync_res.get("ok"))

        if not sync_ok:
            sync_blocked_cycles += 1
            cycle_failed = True
            log(f"cycle={cycles_executed} BLOCKED_DUE_TO_SYNC_FAILURE reason={sync_res.get('reason')}")
        else:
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
        last_push_ok = pushed
        if pushed:
            commits_pushed += 1
        else:
            push_failures += 1

        if max_cycles is not None and cycles_executed >= max_cycles:
            break

        next_slot = (time.time() // interval_seconds + 1) * interval_seconds + 5
        if next_slot > deadline:
            if _should_extend_for_eval_boundary(next_slot, deadline):
                slot_kst = datetime.fromtimestamp(next_slot, tz=timezone.utc).astimezone(KST)
                log(
                    f"HOLDING_FOR_EVAL_BOUNDARY next_slot_kst={slot_kst.isoformat()} "
                    f"overshoot_s={int(next_slot - deadline)}"
                )
                sleep_fn(max(0.0, next_slot - time.time()))
                # Allow one final cycle at the boundary before handing off
                deadline = next_slot - 1
                continue
            sleep_fn(max(0.0, deadline - time.time()))
            break
        sleep_fn(max(0.0, next_slot - time.time()))

    return {
        "round": round_number,
        "branch": branch,
        "ledger_filename": ledger_filename,
        "cycles_executed": cycles_executed,
        "cycle_errors": cycle_errors,
        "sync_blocked_cycles": sync_blocked_cycles,
        "commits_pushed": commits_pushed,
        "push_failures": push_failures,
        "remote_verified": last_push_ok,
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
        ok = commit_and_push_state(workdir, branch, ledger_filename, commit_label=label)
        print(json.dumps({"commit_only": True, "branch": branch, "ledger_file": ledger_filename, "remote_verified": ok}))
        sys.exit(0 if ok else 1)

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
    sys.exit(0 if summary["remote_verified"] else 1)


if __name__ == "__main__":
    main()
