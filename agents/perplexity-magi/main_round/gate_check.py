"""Reusable pre-flight gate for Perplexity MAGI main-round and relay-test workflows.

Prevents cron/auto restarts from trading on stale remote state when a prior run
actually entered the trading loop and failed to push/verify its ledger, while
ignoring runs that never started trading (e.g., queued cron runs cancelled by
GitHub concurrency, or runs stopped early by this gate) and allowing runs whose
Safety commit & push step succeeded even if the Python loop returned non-zero.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Any, Callable

DEFAULT_LOOP_PREFIXES = (
    "Run Main Round ",
    "Run isolated relay test cycles",
)
DEFAULT_SAFETY_STEP_NAME = "Safety commit & push on any exit"

RunJsonFetcher = Callable[[list[str]], str]


def _default_run_gh(args: list[str]) -> str:
    proc = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:4])} failed ({proc.returncode}): {proc.stderr.strip()[:240]}")
    return proc.stdout


def _call_with_retry(
    fn: Callable[[], str],
    *,
    retries: int = 3,
    backoff_seconds: tuple[float, ...] = (1.0, 2.0),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if attempt < retries - 1:
                delay = backoff_seconds[min(attempt, len(backoff_seconds) - 1)]
                sleep_fn(delay)
    assert last_exc is not None
    raise last_exc


def _inspect_run_steps(
    jobs_payload: dict[str, Any],
    *,
    loop_step_prefixes: tuple[str, ...] = DEFAULT_LOOP_PREFIXES,
    safety_step_name: str = DEFAULT_SAFETY_STEP_NAME,
) -> tuple[bool, bool]:
    """Return (loop_started, safety_push_succeeded) for a workflow run's jobs payload."""
    loop_started = False
    safety_push_ok = False
    for job in jobs_payload.get("jobs") or []:
        for step in job.get("steps") or []:
            name = str(step.get("name") or "")
            status = str(step.get("status") or "")
            conclusion = str(step.get("conclusion") or "")
            if any(name.startswith(p) for p in loop_step_prefixes):
                if status == "completed" and conclusion not in ("", "skipped"):
                    loop_started = True
            if name == safety_step_name:
                if status == "completed" and conclusion == "success":
                    safety_push_ok = True
    return loop_started, safety_push_ok


def evaluate_gate(
    *,
    repo: str,
    workflow: str,
    current_run_id: str = "",
    allow_after_failure: bool = False,
    limit: int = 20,
    max_pages: int = 10,
    retries: int = 3,
    run_gh: RunJsonFetcher = _default_run_gh,
    sleep_fn: Callable[[float], None] = time.sleep,
    loop_step_prefixes: tuple[str, ...] = DEFAULT_LOOP_PREFIXES,
    safety_step_name: str = DEFAULT_SAFETY_STEP_NAME,
) -> dict[str, Any]:
    """Evaluate whether a new workflow run is safe to proceed.

    Scans past skipped runs across paginated workflow history so an older unpushed
    failure cannot age out behind repeated gate-blocked cron runs. Fails closed if
    pagination hits max_pages before reaching a decisive run.
    """
    if allow_after_failure:
        return {
            "allow": True,
            "reason": "manual_override_allow_after_failure",
            "checked_run_id": None,
            "skipped_runs": [],
        }

    def _check_batch(batch: list[dict[str, Any]], seen_ids: set[str], skipped: list[dict[str, str]]) -> dict[str, Any] | None:
        for r in batch:
            run_id = str(r.get("databaseId") or r.get("id") or "")
            if not run_id or run_id in seen_ids:
                continue
            seen_ids.add(run_id)
            if current_run_id and run_id == str(current_run_id):
                continue
            conclusion = str(r.get("conclusion") or "")
            if conclusion == "success":
                return {
                    "allow": True,
                    "reason": "prior_run_succeeded",
                    "checked_run_id": run_id,
                    "skipped_runs": skipped,
                }

            try:
                raw_jobs = _call_with_retry(
                    lambda rid=run_id: run_gh([
                        "api", f"repos/{repo}/actions/runs/{rid}/jobs",
                    ]),
                    retries=retries,
                    sleep_fn=sleep_fn,
                )
                jobs_payload = json.loads(raw_jobs)
            except Exception as exc:
                return {
                    "allow": False,
                    "reason": f"gh_jobs_lookup_failed_for_{run_id}:{exc}",
                    "checked_run_id": run_id,
                    "skipped_runs": skipped,
                }

            loop_started, safety_push_ok = _inspect_run_steps(
                jobs_payload,
                loop_step_prefixes=loop_step_prefixes,
                safety_step_name=safety_step_name,
            )
            if not loop_started:
                skipped.append({"run_id": run_id, "conclusion": conclusion, "skip_reason": "trading_loop_never_started"})
                continue

            if safety_push_ok:
                return {
                    "allow": True,
                    "reason": f"prior_run_{conclusion}_but_safety_push_succeeded",
                    "checked_run_id": run_id,
                    "skipped_runs": skipped,
                }

            return {
                "allow": False,
                "reason": f"prior_run_{conclusion}_without_verified_safety_push",
                "checked_run_id": run_id,
                "skipped_runs": skipped,
            }
        return None

    try:
        raw_runs = _call_with_retry(
            lambda: run_gh([
                "run", "list",
                "--repo", repo,
                "--workflow", workflow,
                "--status", "completed",
                "--limit", str(limit),
                "--json", "databaseId,conclusion,url",
            ]),
            retries=retries,
            sleep_fn=sleep_fn,
        )
        first_batch = json.loads(raw_runs)
    except Exception as exc:
        return {
            "allow": False,
            "reason": f"gh_run_list_failed_after_{retries}_retries:{exc}",
            "checked_run_id": None,
            "skipped_runs": [],
        }

    seen_ids: set[str] = set()
    skipped: list[dict[str, str]] = []
    decision = _check_batch(first_batch, seen_ids, skipped)
    if decision is not None:
        return decision

    # Only paginate further when the first batch was completely full of skipped runs.
    if len(first_batch) < limit:
        return {
            "allow": True,
            "reason": "no_blocking_prior_run",
            "checked_run_id": None,
            "skipped_runs": skipped,
        }

    per_page = 100
    exhausted_history = False
    for page in range(1, max_pages + 1):
        try:
            raw_page = _call_with_retry(
                lambda pg=page: run_gh([
                    "api",
                    f"repos/{repo}/actions/workflows/{workflow}/runs?status=completed&per_page={per_page}&page={pg}",
                ]),
                retries=retries,
                sleep_fn=sleep_fn,
            )
            page_payload = json.loads(raw_page)
        except Exception as exc:
            return {
                "allow": False,
                "reason": f"gh_paginated_runs_failed_page_{page}:{exc}",
                "checked_run_id": None,
                "skipped_runs": skipped,
            }

        page_runs = page_payload.get("workflow_runs") or []
        total_count = page_payload.get("total_count")
        decision = _check_batch(page_runs, seen_ids, skipped)
        if decision is not None:
            return decision

        if not page_runs or len(page_runs) < per_page:
            exhausted_history = True
            break
        if isinstance(total_count, int) and page * per_page >= total_count:
            exhausted_history = True
            break

    if not exhausted_history:
        return {
            "allow": False,
            "reason": f"gate_scan_exhausted_without_decisive_run_after_{max_pages}_pages",
            "checked_run_id": None,
            "skipped_runs": skipped,
        }

    return {
        "allow": True,
        "reason": "no_blocking_prior_run",
        "checked_run_id": None,
        "skipped_runs": skipped,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Pre-flight gate against stale remote state.")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    ap.add_argument("--workflow", required=True)
    ap.add_argument("--current-run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    ap.add_argument("--allow-after-failure", default=os.environ.get("ALLOW_AFTER_FAILURE", "false"))
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--retries", type=int, default=3)
    args = ap.parse_args()

    allow_override = str(args.allow_after_failure).lower() == "true"
    res = evaluate_gate(
        repo=args.repo,
        workflow=args.workflow,
        current_run_id=str(args.current_run_id),
        allow_after_failure=allow_override,
        limit=args.limit,
        retries=args.retries,
    )
    print(json.dumps(res, ensure_ascii=False))
    gh_output = os.environ.get("GITHUB_OUTPUT")
    if gh_output:
        with open(gh_output, "a", encoding="utf-8") as fh:
            fh.write(f"gate_allow={str(res['allow']).lower()}\n")
            fh.write(f"gate_reason={res['reason']}\n")
            fh.write(f"checked_run_id={res['checked_run_id'] or ''}\n")

    if not res["allow"]:
        print(
            f"::error::Gate blocked {args.workflow}: {res['reason']} (run_id={res['checked_run_id']}). "
            "Inspect any unpushed-ledger artifact, reconcile remote state, and resume with allow_after_failure=true.",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
