"""Tests for issue-scoped gate filtering, G2 status_done, and G10 multi-PR crash fix."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from gates._lib import (  # noqa: E402
    GATE_DIR,
    GateResult,
    _ctx_dir,
    _ctx_issue_mapping,
    build,
    filter_issue_events,
)


class _CtxDocMixin:
    """Creates a temporary workspace with issue-context/ for UUID bridging.

    Also pins ``QUANT_CONTEXT_DIR`` at the fixture: the bridge resolves docs
    through ``_ctx_dir()`` first, and a host assembly's live issue-context/
    would otherwise shadow the fixture's aliases (same key, different id)."""

    def setUp(self):
        self._tmpdir = Path(tempfile.mkdtemp())
        ctx_dir = self._tmpdir / "issue-context"
        ctx_dir.mkdir()
        # QUANT-34 ↔ uuid-34 (fixture convention)
        (ctx_dir / "QUANT-34.json").write_text(json.dumps({
            "issue": {"key": "QUANT-34", "id": "uuid-34"},
        }), encoding="utf-8")
        # QUANT-30 ↔ uuid-30
        (ctx_dir / "QUANT-30.json").write_text(json.dumps({
            "issue": {"key": "QUANT-30", "id": "uuid-30"},
        }), encoding="utf-8")
        self._prev_ctx_env = os.environ.get("QUANT_CONTEXT_DIR")
        os.environ["QUANT_CONTEXT_DIR"] = str(ctx_dir)
        self._ws = str(self._tmpdir)

    def tearDown(self):
        if self._prev_ctx_env is None:
            os.environ.pop("QUANT_CONTEXT_DIR", None)
        else:
            os.environ["QUANT_CONTEXT_DIR"] = self._prev_ctx_env
        shutil.rmtree(self._tmpdir, ignore_errors=True)


class TestFilterIssueEvents(_CtxDocMixin, unittest.TestCase):
    """The shared trace is scoped to one issue's slice before any gate grades it."""

    def _events(self, raw):
        return build(raw)

    def test_empty_events(self):
        self.assertEqual(filter_issue_events([]), [])

    def test_no_task_started_returns_all(self):
        """With no task_started there is no honest boundary — return unchanged."""
        events = self._events([
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ])
        self.assertEqual(len(filter_issue_events(events, workspace=self._ws)), 1)

    def test_multi_task_started_scopes_to_derived_key(self):
        """When issue_key is not passed, scope to the latest task_started
        (the run's own claim).  No fail-open."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "AAA-1", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ])
        result = filter_issue_events(events, workspace=self._ws)
        # Scopes to BBB-2 (latest task_started): its task_started + iteration_completed
        self.assertEqual(len(result), 2,
                         f"should scope to BBB-2, got {len(result)} events")

    def test_excludes_prior_issue_events_without_identity(self):
        events = self._events([
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "fail"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ])
        result = filter_issue_events(events, workspace=self._ws)
        # Only the task_started and the last iteration_completed
        rounds = [e for e in result if e["action"] == "iteration_completed"]
        self.assertEqual(len(rounds), 1)
        self.assertEqual(rounds[0]["data"]["round"], 1)

    def test_keeps_explicit_identity_match(self):
        events = self._events([
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "x", "target": "m",
                      "issue_id": "BBB-2"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
        ])
        result = filter_issue_events(events, workspace=self._ws)
        self.assertEqual(len(result), 2)

    def test_namespace_split_identifier_vs_uuid(self):
        """task_started.issue_key is the identifier, writeback.issue_id is the
        UUID — same issue, different spellings.  The context doc bridges them."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "ac_judgements", "value": "[]",
                      "target": "m", "issue_id": "uuid-34"}},
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": "x.py", "diff_stat": "1 +1"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "status_done", "value": "done",
                      "target": "m", "issue_id": "uuid-34"}},
        ])
        result = filter_issue_events(events, issue_key="QUANT-34", workspace=self._ws)
        self.assertEqual(len(result), 5,
                         f"all 5 events belong to same issue — got "
                         f"{[e['action'] for e in result]}")

    def test_namespace_split_excludes_other_issue(self):
        """A writeback with a foreign UUID must be excluded — only the
        context-doc-bridged UUID survives."""
        events = self._events([
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "x", "target": "m",
                      "issue_id": "uuid-30"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "y", "target": "m",
                      "issue_id": "uuid-34"}},
        ])
        result = filter_issue_events(events, issue_key="QUANT-34", workspace=self._ws)
        actions = [e["action"] for e in result]
        # task_started + the matching writeback (not the foreign one)
        self.assertEqual(len(result), 2, f"got {actions}")
        # Verify the kept writeback is the right one
        kept_wb = [e for e in result if e["action"] == "writeback"]
        self.assertEqual(kept_wb[0]["data"]["issue_id"], "uuid-34")

    def test_excludes_other_issue_identity(self):
        events = self._events([
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "x", "target": "m",
                      "issue_id": "AAA-1"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
        ])
        result = filter_issue_events(events, workspace=self._ws)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["action"], "task_started")

    def test_explicit_issue_key_param(self):
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "AAA-1", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ])
        result = filter_issue_events(events, issue_key="AAA-1", workspace=self._ws)
        # AAA-1's task_started + first iteration_completed
        rounds = [e for e in result if e["action"] == "iteration_completed"]
        self.assertEqual(len(rounds), 1)

    def test_uuid_as_issue_key_opens_window(self):
        """R6: --issue <UUID> must open the window for task_started.issue_key
        in the identifier namespace.  The bridge maps UUID↔key so the window
        predicate matches both spellings — not just the raw string."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 3, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 4, "verdict": "fail"}},
        ])
        # Pass the UUID (the platform's writeback.issue_id spelling)
        result = filter_issue_events(events, issue_key="uuid-34", workspace=self._ws)
        rounds = [e for e in result if e["action"] == "iteration_completed"]
        self.assertEqual(len(rounds), 4,
                         f"UUID --issue must open the window; got {len(rounds)} rounds")

    def test_legacy_events_without_seq_kept(self):
        events = [
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ]
        result = filter_issue_events(events, workspace=self._ws)
        self.assertEqual(len(result), 2)

    def test_no_task_started_two_issues_latest_wins(self):
        """EDGE A: without task_started, the fallback must pick the LATEST
        writeback's issue_id — not the first (which is the oldest issue)."""
        events = self._events([
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "old", "target": "m",
                      "issue_id": "uuid-OLD-30"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "new1", "target": "m",
                      "issue_id": "uuid-NEW-34"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "new2", "target": "m",
                      "issue_id": "uuid-NEW-34"}},
        ])
        result = filter_issue_events(events, workspace=self._ws)
        wbs = [e for e in result if e["action"] == "writeback"]
        self.assertEqual(len(wbs), 2,
                         f"expected 2 current-issue writebacks, got {len(wbs)}")
        for wb in wbs:
            self.assertEqual(wb["data"]["issue_id"], "uuid-NEW-34")

    def test_cross_issue_context_read_does_not_open_window(self):
        """EDGE B: a context_read naming a neighbouring issue is normal but
        must NOT open that issue's window (alias poisoning)."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 3, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 4, "verdict": "fail"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "context_read", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ])
        result = filter_issue_events(events, issue_key="QUANT-34", workspace=self._ws)
        rounds = [e for e in result if e["action"] == "iteration_completed"]
        self.assertEqual(len(rounds), 1,
                         f"expected 1 round (QUANT-34's), got {len(rounds)}: "
                         f"{[r['data']['round'] for r in rounds]}")
        self.assertEqual(rounds[0]["data"]["round"], 1)

    def test_cross_issue_writeback_does_not_leak(self):
        """EDGE C: a cross-issue writeback in the current segment must not
        make that issue's prior writebacks match via alias absorption.
        Finding 3: in-window foreign writebacks are also dropped."""
        events = self._events([
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "old1", "target": "m",
                      "issue_id": "uuid-30"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "old2", "target": "m",
                      "issue_id": "uuid-30"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "cross", "target": "m",
                      "issue_id": "uuid-30"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "mine", "target": "m",
                      "issue_id": "uuid-34"}},
        ])
        result = filter_issue_events(events, issue_key="QUANT-34", workspace=self._ws)
        wbs = [e for e in result if e["action"] == "writeback"]
        ids = [wb["data"]["issue_id"] for wb in wbs]
        self.assertEqual(ids.count("uuid-30"), 0,
                         f"foreign uuid-30 must be dropped (finding 3), got {ids}")
        self.assertEqual(ids.count("uuid-34"), 1,
                         f"uuid-34 should survive, got {ids}")

    def test_mixed_namespace_without_task_started(self):
        """EDGE D: without task_started, the identifier↔UUID split must still
        resolve — context_read(issue_key) and writeback(issue_id) are the
        same issue in different spellings."""
        events = self._events([
            {"action": "context_read", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "a", "target": "m",
                      "issue_id": "uuid-34"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "b", "target": "m",
                      "issue_id": "uuid-34"}},
        ])
        result = filter_issue_events(events, workspace=self._ws)
        self.assertEqual(len(result), 3,
                         f"all 3 should survive: {[e['action'] for e in result]}")

    def test_f2_uuid_bridge_outside_window(self):
        """Finding 2: a UUID writeback outside the window must be matched via
        the alias set (bidirectional bridge), not dropped by namespace split."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "ac_judgements", "value": "[]",
                      "target": "m", "issue_id": "uuid-34"}},
        ])
        result = filter_issue_events(events, issue_key="QUANT-34", workspace=self._ws)
        wbs = [e for e in result if e["action"] == "writeback"]
        self.assertEqual(len(wbs), 1,
                         f"uuid-34 writeback outside window must survive, "
                         f"got {[e['data']['issue_id'] for e in wbs]}")

    def test_f2_uuid_bridge_pre_window(self):
        """Finding 2: a UUID writeback before the first task_started must
        survive via the heuristic bridge."""
        events = self._events([
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "a", "target": "m",
                      "issue_id": "uuid-34"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ])
        result = filter_issue_events(events, issue_key="QUANT-34", workspace=self._ws)
        wbs = [e for e in result if e["action"] == "writeback"]
        self.assertEqual(len(wbs), 1,
                         f"pre-window uuid-34 writeback must survive, "
                         f"got {[e['data']['issue_id'] for e in wbs]}")

    def test_f3_in_window_foreign_writeback_dropped(self):
        """Finding 3: a writeback naming a different issue is dropped even
        inside the current segment."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "ac_judgements", "value": "pass",
                      "target": "m", "issue_id": "uuid-30"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "ac_judgements", "value": "reject",
                      "target": "m", "issue_id": "uuid-34"}},
        ])
        result = filter_issue_events(events, issue_key="QUANT-34", workspace=self._ws)
        wbs = [e for e in result if e["action"] == "writeback"]
        self.assertEqual(len(wbs), 1,
                         f"only uuid-34 must survive in-window, got "
                         f"{[e['data']['issue_id'] for e in wbs]}")
        self.assertEqual(wbs[0]["data"]["issue_id"], "uuid-34")

    def test_f4_foreign_task_started_dropped(self):
        """Finding 4: a foreign task_started absorbed via context_read alias
        must not be retained — only current_key's task_started opens a window."""
        events = self._events([
            {"action": "context_read", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "x", "target": "m",
                      "issue_id": "uuid-34"}},
        ])
        result = filter_issue_events(events, issue_key="QUANT-34", workspace=self._ws)
        ts = [e for e in result if e["action"] == "task_started"]
        self.assertEqual(len(ts), 1,
                         f"only QUANT-34 task_started must survive, got "
                         f"{[e['data']['issue_key'] for e in ts]}")
        self.assertEqual(ts[0]["data"]["issue_key"], "QUANT-34")


class TestG2StatusDone(unittest.TestCase):
    """G2 accepts status_done=done when pr_merged exists."""

    def test_status_done_after_merge_passes(self):
        from gates.g02_pr_lifecycle import check
        events = build([
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://x/pr/1", "target_branch": "develop",
                      "source_branch": "f", "sha": "abc"}},
            {"action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
                      "test_count": 1, "failed_count": 0}},
            {"action": "pr_merged", "actor": "orchestrator", "phase": "P7",
             "data": {"url": "https://x/pr/1", "merge_commit_sha": "deadbeef"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "status_done", "value": "done",
                      "target": "multica", "issue_id": "QUANT-1"}},
        ])
        result = check(events)
        self.assertTrue(result.passed, f"expected pass, got: {result.evidence}")

    def test_status_done_before_merge_fails(self):
        from gates.g02_pr_lifecycle import check
        events = build([
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://x/pr/1", "target_branch": "develop",
                      "source_branch": "f", "sha": "abc"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "status_done", "value": "done",
                      "target": "multica", "issue_id": "QUANT-1"}},
            {"action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
                      "test_count": 1, "failed_count": 0}},
        ])
        result = check(events)
        self.assertFalse(result.passed)

    def test_status_done_before_later_merge_fails(self):
        """A status_done written BEFORE the merge is premature even if the
        merge lands later in the trace — ordering matters."""
        from gates.g02_pr_lifecycle import check
        events = build([
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://x/pr/1", "target_branch": "develop",
                      "source_branch": "f", "sha": "abc"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "status_done", "value": "done",
                      "target": "multica", "issue_id": "QUANT-1"}},
            {"action": "pr_merged", "actor": "orchestrator", "phase": "P7",
             "data": {"url": "https://x/pr/1", "merge_commit_sha": "deadbeef"}},
            {"action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
                      "test_count": 1, "failed_count": 0}},
        ])
        result = check(events)
        self.assertFalse(result.passed,
                         "status_done at seq 2 is before pr_merged at seq 3")


class TestG10MultiPR(unittest.TestCase):
    """G10 must not crash on multiple pr_created events."""

    def test_multi_pr_no_crash(self):
        from gates.g10_pr_target import check
        events = build([
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://github.com/o/r/pull/1",
                      "target_branch": "develop", "source_branch": "f1",
                      "sha": "aaa"}},
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://github.com/o/r/pull/2",
                      "target_branch": "develop", "source_branch": "f2",
                      "sha": "bbb"}},
        ])

        def offline(_url):
            return None, "unverified: fixture"

        result = check(events, live=offline)
        self.assertTrue(result.passed)
        self.assertIn("2", result.evidence + str(result.detail))

    def test_multi_pr_second_bad_target(self):
        from gates.g10_pr_target import check
        events = build([
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://github.com/o/r/pull/1",
                      "target_branch": "develop", "source_branch": "f1",
                      "sha": "aaa"}},
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://github.com/o/r/pull/2",
                      "target_branch": "main", "source_branch": "f2",
                      "sha": "bbb"}},
        ])

        def offline(_url):
            return None, "unverified: fixture"

        result = check(events, live=offline)
        self.assertFalse(result.passed)


class TestG5IssueScoping(unittest.TestCase):
    """G5 counts only the current issue's iteration_completed."""

    def test_prior_issue_rounds_excluded(self):
        from gates.g05_loop_breaker import check
        events = build([
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 3, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 4, "verdict": "fail"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "pass"}},
        ])
        result = check(events)
        # Without scoping: 6 rounds > 3 → fail. With scoping: 2 rounds → pass.
        self.assertTrue(result.passed, f"expected pass with scoping, got: {result.evidence}")


class TestAcRollupLatestPerId(unittest.TestCase):
    """ac_rollup uses latest-per-ac_id: a corrected judgement supersedes."""

    def test_corrected_judgement_wins(self):
        from gates.finalize import ac_rollup
        items = [
            {"ac_id": "ac1", "verdict": "reject", "reason": "missing",
             "evidence_ref": "task/a.log"},
            {"ac_id": "ac1", "verdict": "pass", "reason": "fixed",
             "evidence_ref": "task/b.log"},
        ]
        result = ac_rollup(items)
        self.assertTrue(result["passed"], f"latest should win: {result}")

    def test_reject_supersedes_pass(self):
        from gates.finalize import ac_rollup
        items = [
            {"ac_id": "ac1", "verdict": "pass", "reason": "ok",
             "evidence_ref": "task/a.log"},
            {"ac_id": "ac1", "verdict": "reject", "reason": "regression",
             "evidence_ref": "task/b.log"},
        ]
        result = ac_rollup(items)
        self.assertFalse(result["passed"])


class TestFinalizeIssueScoping(_CtxDocMixin, unittest.TestCase):
    """H5 check_loop_iteration scopes to the current issue."""

    def test_prior_issue_rounds_excluded(self):
        from gates.finalize import check_loop_iteration
        events = build([
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 3, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 4, "verdict": "fail"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ])
        result = check_loop_iteration(events, workspace=self._ws)
        self.assertTrue(result["passed"], f"expected pass with scoping: {result}")

    def test_layer2_namespace_split_uuid_writebacks_kept(self):
        """Writebacks with UUID issue_id must survive when task_started.issue_key
        is the identifier — the context doc bridges them."""
        from gates.finalize import layer2_verdict
        events = build([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": "x.py", "diff_stat": "1 +1"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "ac_judgements",
                      "value": '[{"ac_id":"ac1","verdict":"pass","reason":"ok","evidence_ref":"task/a.log"}]',
                      "target": "multica",
                      "issue_id": "uuid-34"}},
        ])
        result = layer2_verdict(events, workspace=self._ws)
        self.assertIsNotNone(result, "layer2 should find the ac_judgements writeback")
        self.assertTrue(result["passed"], f"ac_judgements should be read: {result}")

    def test_layer2_needed_on_filtered_events(self):
        """A prior issue's code_changed must not force an AC layer onto the
        current issue (finding 3: layer2_needed before filter)."""
        from gates.finalize import layer2_verdict
        events = build([
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": "old.py", "diff_stat": "1 +1"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
        ])
        result = layer2_verdict(events)
        # After filtering, only task_started remains — no code_changed, so
        # layer2_needed is False and layer2_verdict returns None.
        self.assertIsNone(result,
                          "prior issue's code_changed should not force AC layer")


class TestCtxDirAssemblyRoot(unittest.TestCase):
    """R5 probe 1: quant-context.env sits at the assembly root (HARNESS_ROOT),
    not in the checkout.  These checks exercise that real path — no
    ``_CtxDocMixin`` mock and no ``workspace=`` short-circuit — because the
    bridge is only useful when it reaches the daemon-written docs."""

    ROOT_VARS = ("HARNESS_ROOT", "MULTICA_TASK_WORKSPACES_ROOT", "MULTICA_WORKSPACE_DIR")

    @staticmethod
    def _context_dir_of(envfile: Path) -> Path:
        """Parse QUANT_CONTEXT_DIR out of a quant-context.env, independently of
        the code under test."""
        for line in envfile.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == "QUANT_CONTEXT_DIR":
                return Path(v.strip().strip("'\"")).expanduser()
        raise AssertionError(f"no QUANT_CONTEXT_DIR line in {envfile}")

    def _real_env_file(self) -> Path | None:
        for name in self.ROOT_VARS:
            root = os.environ.get(name)
            if root:
                p = Path(root) / "quant-context.env"
                if p.is_file():
                    return p
        return None

    def test_ctx_dir_reads_real_assembly_env_file(self):
        """Real deployment: _ctx_dir() must land on the docs the daemon wrote.

        Fails when the anchor is ``Path(_lib.py).parent.parent`` (the checkout)
        because that tree has no quant-context.env — the lookup falls through to
        ``~/multica-issue-context`` and the UUID bridge comes back empty."""
        envfile = self._real_env_file()
        if envfile is None:
            self.skipTest("no assembled quant-context.env in this environment")
        expected = self._context_dir_of(envfile)
        docs = [p for p in sorted(expected.glob("*.json"))
                if p.name not in ("index.json", "roster.json")] if expected.is_dir() else []
        if not docs:
            self.skipTest(f"no issue-context docs at {expected}")
        issue = json.loads(docs[0].read_text(encoding="utf-8"))["issue"]
        with mock.patch.dict(os.environ):
            os.environ.pop("QUANT_CONTEXT_DIR", None)
            self.assertEqual(_ctx_dir(), expected)
            self.assertEqual(_ctx_issue_mapping(str(issue["key"])),
                             {str(issue["key"]), str(issue["id"])})

    def test_ctx_dir_prefers_assembly_root_over_checkout(self):
        """Same resolution with a known-good assembly root, so the anchor is
        pinned even where no daemon assembly exists (CI)."""
        checkout_root = GATE_DIR.parent
        self.assertFalse((checkout_root / "quant-context.env").is_file(),
                         "precondition: the checkout must not own quant-context.env")
        asm = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, asm, ignore_errors=True)
        (asm / "quant-context.env").write_text(
            f"QUANT_CONTEXT_DIR='{asm}/issue-context'\n", encoding="utf-8")
        ctx = asm / "issue-context"
        ctx.mkdir()
        (ctx / "QUANT-34.json").write_text(
            json.dumps({"issue": {"key": "QUANT-34", "id": "uuid-34"}}),
            encoding="utf-8")
        for name in self.ROOT_VARS:
            with self.subTest(root_var=name):
                with mock.patch.dict(os.environ):
                    os.environ.pop("QUANT_CONTEXT_DIR", None)
                    for other in self.ROOT_VARS:
                        os.environ.pop(other, None)
                    os.environ[name] = str(asm)
                    self.assertEqual(_ctx_dir(), ctx)
                    self.assertEqual(_ctx_issue_mapping("QUANT-34"),
                                     {"QUANT-34", "uuid-34"})


class TestRunCliSignatureRegression(unittest.TestCase):
    """QUANT-34 regression: run_cli passes issue_key= to every gate's check().
    A gate that does not accept it raises TypeError at line 731 of _lib.
    This test calls check() with the run_cli signature on every gate module."""

    # Every gate module by file stem, discovered rather than listed. A list
    # of twenty-nine names is a list that goes stale the day a thirtieth gate
    # lands -- and it did: G30 shipped while this still said "all 29".
    # run_cli's contract is that *every* module accepts the same signature, so
    # the set to check is whatever `gates/g*.py` holds.
    @staticmethod
    def _gate_stems():
        gdir = Path(__file__).resolve().parent.parent / "gates"
        return sorted(p.stem for p in gdir.glob("g*.py") if p.stem[1:2].isdigit())

    def _load(self, stem):
        import importlib
        return importlib.import_module(f"gates.{stem}")

    def test_gate_discovery_is_not_empty(self):
        """An empty glob would make the two loops below vacuously green."""
        stems = self._gate_stems()
        self.assertGreater(len(stems), 20, f"discovered {len(stems)} gate modules")
        self.assertIn("g30_claims_verifiable", stems)

    def test_all_gates_accept_issue_key_kwarg(self):
        """run_cli calls check(events, workspace, issue_key=...). Every gate
        must accept that signature or the CLI crashes with TypeError."""
        events = build([])
        for stem in self._gate_stems():
            with self.subTest(gate=stem):
                mod = self._load(stem)
                # This is exactly the call run_cli makes at _lib.py:731.
                result = mod.check(events, workspace=None, issue_key=None)
                self.assertIsInstance(result, GateResult,
                                      f"{stem}.check returned {type(result).__name__}")

    def test_run_cli_no_typeerror_on_all_gates(self):
        """End-to-end: invoke run_cli with --trace on every gate. The gate
        must exit cleanly (0 or 1), not crash with TypeError."""
        import io
        import contextlib
        from gates._lib import run_cli
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        trace = tmp / "trace.jsonl"
        trace.write_text("[]\n", encoding="utf-8")
        for stem in self._gate_stems():
            with self.subTest(gate=stem):
                mod = self._load(stem)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), \
                     contextlib.redirect_stderr(buf):
                    rc = run_cli(mod, ["--trace", str(trace)])
                self.assertIn(rc, (0, 1, 2),
                              f"{stem}: run_cli returned {rc}\n{buf.getvalue()}")
                self.assertNotIn("TypeError", buf.getvalue(),
                                 f"{stem}: TypeError in output\n{buf.getvalue()}")


class TestAllGatesFilterIssueEvents(_CtxDocMixin, unittest.TestCase):
    """Second-opinion mandatory: every gate must scope events to the current
    issue.  The test verifies that foreign events are dropped by asserting
    the gate's *view* changes: with the foreign events visible the gate
    reaches one verdict, with them filtered it reaches another."""

    def _events(self, raw):
        return build(raw)

    def _check_gate(self, stem, events, issue_key="QUANT-34"):
        import importlib
        mod = importlib.import_module(f"gates.{stem}")
        return mod.check(events, workspace=self._ws, issue_key=issue_key)

    def _filtered_len(self, events, issue_key="QUANT-34"):
        return len(filter_issue_events(events, issue_key=issue_key, workspace=self._ws))

    def test_filter_drops_foreign_events(self):
        """The core invariant: events in another issue's window are dropped."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "p", "exit_code": 0, "log_path": "t.log",
                      "test_count": 1, "failed_count": 0}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
        ])
        self.assertEqual(self._filtered_len(events), 2,
                         "QUANT-30 window events must be dropped")

    def test_g19_second_opinion_is_per_issue(self):
        """G19 HIGH: foreign ocr verdict must not serve as this issue's
        second opinion.  Current has review; foreign has ocr.  Filtered →
        G19 sees only review → no independent second → fails."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "review_verdict", "actor": "review", "phase": "P4",
             "data": {"verdict": "approved", "reviewer": "review",
                      "findings_count": 0, "must_fix_count": 0}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "review_verdict", "actor": "ocr", "phase": "P4",
             "data": {"verdict": "approved", "reviewer": "ocr",
                      "findings_count": 0, "must_fix_count": 0}},
        ])
        result = self._check_gate("g19_thirdparty_review", events)
        self.assertFalse(result.passed,
                         "foreign ocr verdict must not satisfy G19 second opinion")

    def test_g24_merge_is_per_issue(self):
        """G24 HIGH: foreign pr_merged must not count.  Current has only
        code_changed; foreign has pr_merged + status_done.  Filtered →
        G24 sees no merge → passes vacuously (no merge to close out)."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "pr_merged", "actor": "orchestrator", "phase": "P7",
             "data": {"url": "https://x/pr/1", "merge_commit_sha": "abc"}},
            {"action": "writeback", "actor": "orchestrator", "phase": "P7",
             "data": {"field": "status_done", "value": "done", "target": "m",
                      "issue_id": "uuid-30"}},
        ])
        result = self._check_gate("g24_finalize_monopoly", events)
        self.assertTrue(result.passed,
                        "foreign merge must not leak into G24")

    def test_g25_plan_is_per_issue(self):
        """G25 HIGH: foreign plan_finalized must not make a skipped plan
        look planned.  Current has a worker handoff but no plan; foreign has
        plan_finalized.  Filtered → G25 sees no plan → fails."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "handoff_enqueued", "actor": "orchestrator", "phase": "M-1",
             "data": {"next_agent": "dev", "task": "implement"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "plan_finalized", "actor": "plan", "phase": "P1",
             "data": {"path": "task/plan.md", "ac_count": 1}},
        ])
        result = self._check_gate("g25_plan_before_work", events)
        self.assertFalse(result.passed,
                         "foreign plan_finalized must not satisfy G25")

    def test_g27_branch_cleanup_is_per_issue(self):
        """G27 HIGH: foreign pr_merged must not fail this issue for missing
        branch_deleted.  Current has test_run only; foreign has pr_merged."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "p", "exit_code": 0, "log_path": "t.log",
                      "test_count": 1, "failed_count": 0}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "pr_merged", "actor": "orchestrator", "phase": "P7",
             "data": {"url": "https://x/pr/1", "merge_commit_sha": "abc"}},
        ])
        result = self._check_gate("g27_branch_cleaned", events)
        self.assertTrue(result.passed,
                        "foreign pr_merged must not fail G27")

    def test_g29_description_settlement_is_per_issue(self):
        """G29 HIGH: foreign writeback must not settle this issue's
        plan description gate.  Current has plan_finalized only."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "plan_finalized", "actor": "plan", "phase": "P1",
             "data": {"path": "task/plan.md", "ac_count": 1}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "description_backfill", "value": "filled",
                      "target": "m", "issue_id": "uuid-30"}},
        ])
        result = self._check_gate("g29_plan_description_settled", events)
        self.assertFalse(result.passed,
                         "foreign writeback must not settle G29")

    def test_g18_approval_is_per_issue(self):
        """G18 HIGH: foreign prod_op_approved must not authorise this
        issue's operation."""
        events = self._events([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "prod_op_executed", "actor": "dev", "phase": "P7",
             "data": {"op": "prod_merge"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"}},
            {"action": "prod_op_approved", "actor": "human", "phase": "M-1",
             "data": {"op": "prod_merge", "approved_by": "human",
                      "expires_at": "2099-12-31"}},
        ])
        result = self._check_gate("g18_prod_op_approval", events)
        self.assertFalse(result.passed,
                         "foreign prod_op_approved must not authorise G18")


if __name__ == "__main__":
    unittest.main()
