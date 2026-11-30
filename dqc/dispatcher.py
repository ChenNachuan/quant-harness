#!/usr/bin/env python3
"""Stateless DQC issue dispatcher (cron-driven, outside Multica agent sandbox).

Scan-decide-act CLI modeled after bin/orch_reconcile.py:
- Reads $QUANT_DATA_ROOT/dqc/issues.jsonl merged with issue_updates.jsonl.
- Enforces single-writer separation: Harness ONLY appends to issue_updates.jsonl.
- Enforces same-day idempotency so repeated cron triggers do not re-execute
  refetch/investigate for the same issue_id on the same day.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dqc.contract import (  # noqa: E402
    DQCIssue,
    DQCIssueUpdate,
    MonitorState,
    append_issue_update,
    append_jsonl_locked,
    dqc_dir,
    exemptions_pending_path,
    load_dispatched_today,
    load_effective_issues,
)
from dqc.investigate import run_investigation  # noqa: E402
from dqc.refetch import DEFAULT_TIMEOUT_SEC, execute_refetch  # noqa: E402

MONITOR_ESCALATION_DAYS = 3
OVERDUE_DAYS = 3


@dataclass
class DispatchSummary:
    scanned_total: int = 0
    open_count: int = 0
    skipped_same_day: int = 0
    auto_resolved: int = 0
    refetch_failed: int = 0
    investigated: int = 0
    monitored: int = 0
    monitor_escalated: int = 0
    exempted: int = 0
    overdue_count: int = 0
    overdue_issue_ids: list[str] = field(default_factory=list)
    critical_alerts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def send_webhook(webhook_url: str, title: str, text: str) -> tuple[bool, str]:
    """Send a generic Feishu/DingTalk-compatible JSON webhook notification."""
    payload = {
        "msg_type": "text",
        "msgtype": "text",
        "content": {"text": f"[{title}]\n{text}"},
        "text": {"content": f"[{title}]\n{text}"},
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return (200 <= resp.status < 300), f"http {resp.status}"
    except (urllib.error.URLError, OSError) as exc:
        return False, str(exc)


def _parse_iso_datetime(raw: str) -> _dt.datetime | None:
    try:
        dt = _dt.datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        return dt
    except ValueError:
        return None


def find_overdue_issues(
    issues: list[DQCIssue],
    now: _dt.datetime,
    threshold_days: int = OVERDUE_DAYS,
) -> list[DQCIssue]:
    cutoff = now - _dt.timedelta(days=threshold_days)
    overdue: list[DQCIssue] = []
    for issue in issues:
        if issue.status != "open":
            continue
        created = _parse_iso_datetime(issue.created_at)
        if created is not None and created <= cutoff:
            overdue.append(issue)
    return overdue


def dispatch_issues(
    data_root: Path,
    platform_root: Path | None,
    *,
    dry_run: bool = False,
    webhook_url: str | None = None,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    now: _dt.datetime | None = None,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    notifier: Callable[[str, str, str], tuple[bool, str]] = send_webhook,
) -> DispatchSummary:
    now_dt = now or _dt.datetime.now(_dt.timezone.utc).astimezone()
    now_iso = now_dt.isoformat(timespec="seconds")
    today_str = now_dt.date().isoformat()

    lock_fh = None
    if not dry_run:
        dqc_dir(data_root).mkdir(parents=True, exist_ok=True)
        lock_path = dqc_dir(data_root) / ".dispatch.lock"
        lock_fh = lock_path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            lock_fh.close()
            raise RuntimeError("another dqc-dispatch instance is already running") from exc

    try:
        effective, warnings = load_effective_issues(data_root)
        dispatched_today = load_dispatched_today(data_root, today_str)
        monitor_state = MonitorState.load_or_rebuild(data_root, effective)

        summary = DispatchSummary(
            scanned_total=len(effective),
            warnings=list(warnings),
            dry_run=dry_run,
        )

        open_issues = [i for i in effective if i.status == "open"]
        summary.open_count = len(open_issues)

        for issue in open_issues:
            if issue.issue_id in dispatched_today:
                summary.skipped_same_day += 1
                continue

            action = issue.suggested_action
            if action in ("refetch", "backfill"):
                if platform_root is None:
                    summary.warnings.append(
                        f"{issue.issue_id}: skipped {action} (QUANT_PLATFORM_ROOT unset)"
                    )
                    continue
                res = execute_refetch(
                    issue,
                    platform_root,
                    timeout=timeout,
                    dry_run=dry_run,
                    runner=runner,
                )
                if res.final_status == "auto_resolved":
                    summary.auto_resolved += 1
                else:
                    summary.refetch_failed += 1
                if res.needs_critical_alert:
                    msg = (
                        f"DQC CRITICAL: {issue.issue_id} ({issue.asset_type} {issue.trade_date}) "
                        f"{res.resolution}: {res.error_summary}"
                    )
                    summary.critical_alerts.append(msg)
                    if webhook_url and not dry_run:
                        ok, detail = notifier(webhook_url, "DQC CRITICAL", msg)
                        if not ok:
                            summary.warnings.append(f"webhook failed: {detail}")
                if not dry_run:
                    append_issue_update(
                        data_root,
                        DQCIssueUpdate(
                            issue_id=issue.issue_id,
                            status=res.final_status,
                            updated_at=now_iso,
                            resolved_at=now_iso if res.final_status == "auto_resolved" else None,
                            resolution=res.resolution,
                            dispatched_action=action,
                            dispatch_date=today_str,
                            detail=res.to_dict(),
                        ),
                    )
                    dispatched_today.add(issue.issue_id)

            elif action == "investigate":
                inv = run_investigation(issue, data_root, dry_run=dry_run, now=now_dt)
                summary.investigated += 1
                if not dry_run:
                    append_issue_update(
                        data_root,
                        DQCIssueUpdate(
                            issue_id=issue.issue_id,
                            status="open",
                            updated_at=now_iso,
                            resolution=f"investigation_report:{inv.report_path.name}",
                            dispatched_action="investigate",
                            dispatch_date=today_str,
                        ),
                    )
                    dispatched_today.add(issue.issue_id)

            elif action == "monitor":
                streak = monitor_state.record_trigger(
                    issue.asset_type, issue.rule_id, issue.trade_date
                )
                if streak >= MONITOR_ESCALATION_DAYS:
                    inv = run_investigation(issue, data_root, dry_run=dry_run, now=now_dt)
                    summary.monitor_escalated += 1
                    if not dry_run:
                        append_issue_update(
                            data_root,
                            DQCIssueUpdate(
                                issue_id=issue.issue_id,
                                status="open",
                                updated_at=now_iso,
                                resolution=f"escalated_to_investigate_after_{streak}d:{inv.report_path.name}",
                                dispatched_action="monitor_escalated",
                                dispatch_date=today_str,
                                detail={"consecutive_days": streak},
                            ),
                        )
                        dispatched_today.add(issue.issue_id)
                else:
                    summary.monitored += 1
                    if not dry_run:
                        append_issue_update(
                            data_root,
                            DQCIssueUpdate(
                                issue_id=issue.issue_id,
                                status="open",
                                updated_at=now_iso,
                                resolution=f"monitored_streak_{streak}d",
                                dispatched_action="monitor",
                                dispatch_date=today_str,
                                detail={"consecutive_days": streak},
                            ),
                        )
                        dispatched_today.add(issue.issue_id)

            elif action == "exempt":
                summary.exempted += 1
                if not dry_run:
                    append_jsonl_locked(
                        exemptions_pending_path(data_root),
                        {
                            "issue_id": issue.issue_id,
                            "asset_type": issue.asset_type,
                            "rule_id": issue.rule_id,
                            "action_params": issue.action_params,
                            "recorded_at": now_iso,
                        },
                    )
                    append_issue_update(
                        data_root,
                        DQCIssueUpdate(
                            issue_id=issue.issue_id,
                            status="exempted",
                            updated_at=now_iso,
                            resolved_at=now_iso,
                            resolution="added_to_exemptions",
                            dispatched_action="exempt",
                            dispatch_date=today_str,
                        ),
                    )
                    dispatched_today.add(issue.issue_id)

        if not dry_run:
            monitor_state.save()

        # Re-read effective status for overdue scan after today's updates
        post_effective, _ = load_effective_issues(data_root)
        overdue = find_overdue_issues(post_effective, now_dt, OVERDUE_DAYS)
        summary.overdue_count = len(overdue)
        summary.overdue_issue_ids = [i.issue_id for i in overdue]
        if overdue and webhook_url and not dry_run:
            lines = [
                f"- {i.issue_id} ({i.asset_type}, {i.trade_date}, {i.suggested_action})"
                for i in overdue
            ]
            ok, detail = notifier(
                webhook_url,
                f"DQC Overdue > {OVERDUE_DAYS}d ({len(overdue)})",
                "\n".join(lines),
            )
            if not ok:
                summary.warnings.append(f"overdue webhook failed: {detail}")

        return summary
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            finally:
                lock_fh.close()


def self_test() -> int:
    """Built-in smoke test (no external platform or network needed)."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p_root = root / "platform"
        p_root.mkdir()
        dqc_p = dqc_dir(root)
        dqc_p.mkdir(parents=True)
        (dqc_p / "issues.jsonl").write_text(
            json.dumps(
                {
                    "issue_id": "DQC-20261130-bars_daily-L01-0001",
                    "run_id": "run-1",
                    "created_at": "2026-11-30T16:10:00+08:00",
                    "asset_type": "bars_daily",
                    "trade_date": "2026-11-30",
                    "source": "straightflush",
                    "category": "data_repair",
                    "severity": "CRITICAL",
                    "rule_id": "L01",
                    "rule_name": "price_positive",
                    "description": "self-test",
                    "suggested_action": "refetch",
                    "action_params": {
                        "asset_type": "bars_daily",
                        "trade_date": "2026-11-30",
                        "retry_source": "straightflush",
                        "fallback_source": "qdc",
                    },
                    "status": "open",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        res = dispatch_issues(
            root,
            p_root,
            runner=lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, "", ""),
        )
        assert res.auto_resolved == 1, res
        # Second run same day must be idempotent
        res2 = dispatch_issues(
            root,
            p_root,
            runner=lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, "", ""),
        )
        assert res2.open_count == 0 and res2.auto_resolved == 0, res2
    print("dqc-dispatch self-test: OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dqc-dispatch",
        description="Stateless DQC issue dispatcher for cron/pipeline invocation.",
    )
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
    parser.add_argument(
        "--webhook-url",
        default=os.environ.get("DQC_WEBHOOK_URL", ""),
        help="Optional Feishu/DingTalk webhook URL",
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    if not args.data_root:
        print(
            "dqc-dispatch: --data-root (or QUANT_DATA_ROOT) is required",
            file=sys.stderr,
        )
        return 2

    platform_root = Path(args.platform_root) if args.platform_root else None
    summary = dispatch_issues(
        Path(args.data_root),
        platform_root,
        dry_run=args.dry_run,
        webhook_url=args.webhook_url or None,
        timeout=args.timeout,
    )
    if args.json:
        print(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(
            f"dqc-dispatch: scanned={summary.scanned_total} open={summary.open_count} "
            f"resolved={summary.auto_resolved} failed={summary.refetch_failed} "
            f"investigated={summary.investigated} monitored={summary.monitored} "
            f"escalated={summary.monitor_escalated} exempted={summary.exempted} "
            f"overdue={summary.overdue_count} skipped_same_day={summary.skipped_same_day}"
        )
    return 1 if summary.refetch_failed > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
