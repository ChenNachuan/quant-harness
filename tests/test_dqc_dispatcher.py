"""Unit tests for dqc.dispatcher, dqc.refetch, dqc.investigate, and zero-coupling."""

from __future__ import annotations

import ast
import datetime as _dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dqc.contract import DQCIssue, issues_path, load_effective_issues, updates_path  # noqa: E402
from dqc.dispatcher import dispatch_issues  # noqa: E402


def _make_issue(issue_id: str, action: str, **overrides) -> dict:
    base = {
        "issue_id": issue_id,
        "run_id": "run-1",
        "created_at": "2026-11-30T16:10:00+08:00",
        "asset_type": "bars_daily",
        "trade_date": "2026-11-30",
        "source": "straightflush",
        "secondary_source": "qdc",
        "category": "data_repair",
        "severity": "CRITICAL",
        "rule_id": "L01",
        "rule_name": "price_positive",
        "description": "test issue",
        "sample_tickers": ["600519.SH"],
        "suggested_action": action,
        "action_params": {
            "asset_type": "bars_daily",
            "trade_date": "2026-11-30",
            "retry_source": "straightflush",
            "fallback_source": "qdc",
            "field": "amount",
            "primary": "straightflush",
            "secondary": "qdc",
            "max_abs_diff": 12500.5,
        },
        "status": "open",
    }
    base.update(overrides)
    return base


def _write_issues(root: Path, rows: list[dict]) -> None:
    p = issues_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


class TestDQCDispatcher(unittest.TestCase):
    def test_zero_coupling_no_quant_platform_imports(self) -> None:
        for py_file in (REPO_ROOT / "dqc").glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name.startswith("quant_platform"),
                            f"{py_file} imports {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        node.module.startswith("quant_platform"),
                        f"{py_file} imports from {node.module}",
                    )

    def test_refetch_primary_success_and_same_day_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plat = root / "platform"
            plat.mkdir()
            _write_issues(root, [_make_issue("DQC-R1", "refetch")])

            calls: list[list[str]] = []

            def fake_runner(cmd, **kwargs):
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "", "")

            now = _dt.datetime.fromisoformat("2026-11-30T16:15:00+08:00")
            s1 = dispatch_issues(root, plat, now=now, runner=fake_runner)
            self.assertEqual(s1.auto_resolved, 1)
            self.assertEqual(len(calls), 1)
            self.assertIn("straightflush", calls[0])
            self.assertIn("--force", calls[0])

            # Second run same day: must not re-run fetch_daily
            s2 = dispatch_issues(root, plat, now=now, runner=fake_runner)
            self.assertEqual(s2.open_count, 0)
            self.assertEqual(len(calls), 1)

    def test_refetch_fallback_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plat = root / "platform"
            plat.mkdir()
            _write_issues(root, [_make_issue("DQC-R2", "refetch")])

            sources_called: list[str] = []

            def fake_runner(cmd, **kwargs):
                src = cmd[cmd.index("--source") + 1]
                sources_called.append(src)
                rc = 1 if src == "straightflush" else 0
                return subprocess.CompletedProcess(cmd, rc, "", "primary err" if rc else "")

            now = _dt.datetime.fromisoformat("2026-11-30T16:15:00+08:00")
            s = dispatch_issues(root, plat, now=now, runner=fake_runner)
            self.assertEqual(sources_called, ["straightflush", "qdc"])
            self.assertEqual(s.auto_resolved, 1)
            eff, _ = load_effective_issues(root)
            self.assertEqual(eff[0].resolution, "backfill_from_qdc")

    def test_refetch_double_fail_alerts_and_skips_repeat_same_day(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plat = root / "platform"
            plat.mkdir()
            _write_issues(root, [_make_issue("DQC-R3", "refetch")])

            calls = 0
            alerts: list[tuple[str, str, str]] = []

            def fake_runner(cmd, **kwargs):
                nonlocal calls
                calls += 1
                return subprocess.CompletedProcess(cmd, 1, "", "boom")

            def fake_notify(url, title, text):
                alerts.append((url, title, text))
                return True, "ok"

            now = _dt.datetime.fromisoformat("2026-11-30T16:15:00+08:00")
            s1 = dispatch_issues(
                root,
                plat,
                webhook_url="https://hook.invalid/test",
                now=now,
                runner=fake_runner,
                notifier=fake_notify,
            )
            self.assertEqual(s1.refetch_failed, 1)
            self.assertEqual(calls, 2)
            self.assertEqual(len(alerts), 1)
            self.assertIn("DQC CRITICAL", alerts[0][1])

            # Repeated cron run on same day stays open and does NOT re-hammer CLI
            s2 = dispatch_issues(
                root,
                plat,
                webhook_url="https://hook.invalid/test",
                now=now,
                runner=fake_runner,
                notifier=fake_notify,
            )
            self.assertEqual(s2.skipped_same_day, 1)
            self.assertEqual(calls, 2)

    def test_monitor_3day_escalation_and_timestamped_reports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plat = root / "platform"
            plat.mkdir()
            _write_issues(
                root,
                [
                    _make_issue(
                        "DQC-M1",
                        "monitor",
                        trade_date="2026-11-26",
                        created_at="2026-11-26T16:10:00+08:00",
                        rule_id="cross_check",
                    ),
                    _make_issue(
                        "DQC-M2",
                        "monitor",
                        trade_date="2026-11-27",
                        created_at="2026-11-27T16:10:00+08:00",
                        rule_id="cross_check",
                    ),
                    _make_issue(
                        "DQC-M3",
                        "monitor",
                        trade_date="2026-11-30",
                        created_at="2026-11-30T16:10:00+08:00",
                        rule_id="cross_check",
                    ),
                ],
            )
            now = _dt.datetime.fromisoformat("2026-11-30T16:05:00+08:00")
            s = dispatch_issues(root, plat, now=now)
            # First two days monitor, 3rd day escalates to investigate + report
            self.assertEqual(s.monitored, 2)
            self.assertEqual(s.monitor_escalated, 1)
            # DQC-M1 is > 3 days old (2026-11-26 -> 2026-11-30)
            self.assertEqual(s.overdue_issue_ids, ["DQC-M1"])
            reports = list((root / "dqc" / "reports").glob("DQC-M3_*.md"))
            self.assertEqual(len(reports), 1)
            content = reports[0].read_text(encoding="utf-8")
            self.assertIn("真错需升级", content)

    def test_dry_run_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plat = root / "platform"
            plat.mkdir()
            _write_issues(
                root,
                [
                    _make_issue("DQC-D1", "refetch"),
                    _make_issue("DQC-D2", "investigate"),
                    _make_issue("DQC-D3", "exempt"),
                ],
            )
            now = _dt.datetime.fromisoformat("2026-11-30T16:15:00+08:00")
            s = dispatch_issues(root, plat, dry_run=True, now=now)
            self.assertTrue(s.dry_run)
            self.assertEqual(s.auto_resolved, 1)
            self.assertEqual(s.investigated, 1)
            self.assertEqual(s.exempted, 1)
            self.assertFalse(updates_path(root).exists())
            self.assertFalse((root / "dqc" / "reports").exists())


if __name__ == "__main__":
    unittest.main()
