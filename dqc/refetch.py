#!/usr/bin/env python3
"""DQC refetch & fallback backfill executor.

Invokes Quant-Platform's CLI (`python -m scripts.ingestion.fetch_daily ... --force`)
via subprocess. Zero Python imports from Quant-Platform.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dqc.contract import (  # noqa: E402
    DQCIssue,
    DQCIssueUpdate,
    append_issue_update,
    load_effective_issues,
)

DEFAULT_TIMEOUT_SEC = 300


@dataclass
class RefetchResult:
    issue_id: str
    final_status: str
    resolution: str
    primary_source: str
    primary_exit_code: int | None
    fallback_source: str | None = None
    fallback_exit_code: int | None = None
    fallback_used: bool = False
    needs_critical_alert: bool = False
    error_summary: str | None = None
    dry_run: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def build_fetch_cmd(
    asset_type: str,
    trade_date: str,
    source: str,
    python_exe: str | None = None,
) -> list[str]:
    return [
        python_exe or sys.executable,
        "-m",
        "scripts.ingestion.fetch_daily",
        "--asset-type",
        asset_type,
        "--date",
        trade_date,
        "--source",
        source,
        "--force",
    ]


def _run_fetch(
    cmd: list[str],
    platform_root: Path,
    timeout: int,
    runner: Callable[..., subprocess.CompletedProcess],
) -> tuple[int, str]:
    try:
        proc = runner(
            cmd,
            cwd=str(platform_root),
            timeout=timeout,
            capture_output=True,
            text=True,
        )
        err = (proc.stderr or proc.stdout or "").strip()
        return proc.returncode, err[-500:] if len(err) > 500 else err
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout}s"
    except OSError as exc:
        return 127, f"subprocess error: {exc}"


def execute_refetch(
    issue: DQCIssue,
    platform_root: Path,
    *,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    dry_run: bool = False,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    python_exe: str | None = None,
) -> RefetchResult:
    """Execute primary refetch and optional fallback backfill for one DQCIssue."""
    params = issue.action_params or {}
    asset_type = str(params.get("asset_type") or issue.asset_type)
    trade_date = str(params.get("trade_date") or issue.trade_date)
    retry_source = str(params.get("retry_source") or issue.source)
    fallback_source = params.get("fallback_source") or issue.secondary_source
    if fallback_source is not None:
        fallback_source = str(fallback_source)

    # Direct backfill action targets fallback_source immediately when specified.
    if issue.suggested_action == "backfill" and fallback_source:
        cmd = build_fetch_cmd(asset_type, trade_date, fallback_source, python_exe)
        if dry_run:
            return RefetchResult(
                issue_id=issue.issue_id,
                final_status="auto_resolved",
                resolution=f"dry_run:backfill_from_{fallback_source}",
                primary_source=fallback_source,
                primary_exit_code=0,
                fallback_source=fallback_source,
                fallback_used=True,
                dry_run=True,
            )
        rc, err = _run_fetch(cmd, platform_root, timeout, runner)
        if rc == 0:
            return RefetchResult(
                issue_id=issue.issue_id,
                final_status="auto_resolved",
                resolution=f"backfill_from_{fallback_source}",
                primary_source=fallback_source,
                primary_exit_code=0,
                fallback_source=fallback_source,
                fallback_exit_code=0,
                fallback_used=True,
            )
        return RefetchResult(
            issue_id=issue.issue_id,
            final_status="open",
            resolution="backfill_failed",
            primary_source=fallback_source,
            primary_exit_code=rc,
            fallback_source=fallback_source,
            fallback_exit_code=rc,
            fallback_used=True,
            needs_critical_alert=True,
            error_summary=err or f"exit {rc}",
        )

    primary_cmd = build_fetch_cmd(asset_type, trade_date, retry_source, python_exe)
    if dry_run:
        return RefetchResult(
            issue_id=issue.issue_id,
            final_status="auto_resolved",
            resolution="dry_run:refetch_success",
            primary_source=retry_source,
            primary_exit_code=0,
            fallback_source=fallback_source,
            dry_run=True,
        )

    rc_primary, err_primary = _run_fetch(primary_cmd, platform_root, timeout, runner)
    if rc_primary == 0:
        return RefetchResult(
            issue_id=issue.issue_id,
            final_status="auto_resolved",
            resolution="refetch_success",
            primary_source=retry_source,
            primary_exit_code=0,
            fallback_source=fallback_source,
        )

    if fallback_source and fallback_source != retry_source:
        fb_cmd = build_fetch_cmd(asset_type, trade_date, fallback_source, python_exe)
        rc_fb, err_fb = _run_fetch(fb_cmd, platform_root, timeout, runner)
        if rc_fb == 0:
            return RefetchResult(
                issue_id=issue.issue_id,
                final_status="auto_resolved",
                resolution=f"backfill_from_{fallback_source}",
                primary_source=retry_source,
                primary_exit_code=rc_primary,
                fallback_source=fallback_source,
                fallback_exit_code=0,
                fallback_used=True,
            )
        return RefetchResult(
            issue_id=issue.issue_id,
            final_status="open",
            resolution="refetch_failed_both_sources",
            primary_source=retry_source,
            primary_exit_code=rc_primary,
            fallback_source=fallback_source,
            fallback_exit_code=rc_fb,
            fallback_used=True,
            needs_critical_alert=True,
            error_summary=f"primary({retry_source})={rc_primary}: {err_primary}; "
                          f"fallback({fallback_source})={rc_fb}: {err_fb}",
        )

    return RefetchResult(
        issue_id=issue.issue_id,
        final_status="open",
        resolution="refetch_failed_no_fallback",
        primary_source=retry_source,
        primary_exit_code=rc_primary,
        fallback_source=fallback_source,
        needs_critical_alert=True,
        error_summary=err_primary or f"exit {rc_primary}",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dqc-refetch",
        description="Execute refetch/backfill for a single open DQC issue.",
    )
    parser.add_argument("--issue-id", required=True, help="Target DQC issue_id")
    parser.add_argument(
        "--data-root",
        default=os.environ.get("QUANT_DATA_ROOT", ""),
        help="Path to $QUANT_DATA_ROOT",
    )
    parser.add_argument(
        "--platform-root",
        default=os.environ.get("QUANT_PLATFORM_ROOT", ""),
        help="Path to Quant-Platform checkout",
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if not args.data_root or not args.platform_root:
        print(
            "dqc-refetch: --data-root (or QUANT_DATA_ROOT) and "
            "--platform-root (or QUANT_PLATFORM_ROOT) are required",
            file=sys.stderr,
        )
        return 2

    data_root = Path(args.data_root)
    platform_root = Path(args.platform_root)
    issues, _ = load_effective_issues(data_root)
    target = next((i for i in issues if i.issue_id == args.issue_id), None)
    if target is None:
        print(f"dqc-refetch: issue not found: {args.issue_id}", file=sys.stderr)
        return 2

    res = execute_refetch(
        target, platform_root, timeout=args.timeout, dry_run=args.dry_run
    )
    if not args.dry_run:
        now_dt = _dt.datetime.now(_dt.timezone.utc).astimezone()
        now_iso = now_dt.isoformat(timespec="seconds")
        today_str = now_dt.date().isoformat()
        resolved_at = now_iso if res.final_status == "auto_resolved" else None
        append_issue_update(
            data_root,
            DQCIssueUpdate(
                issue_id=target.issue_id,
                status=res.final_status,
                updated_at=now_iso,
                resolved_at=resolved_at,
                resolution=res.resolution,
                dispatched_action=target.suggested_action,
                dispatch_date=today_str,
                detail=res.to_dict(),
            ),
        )

    if args.json:
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"{res.issue_id}: status={res.final_status} resolution={res.resolution}")

    return 0 if res.final_status == "auto_resolved" else 1


if __name__ == "__main__":
    raise SystemExit(main())
