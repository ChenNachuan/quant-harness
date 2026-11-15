"""Unit tests for tools/trace_writer.py — closed action set and required fields."""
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

from gates._lib import read_events  # noqa: E402
from tools.trace_writer import (  # noqa: E402
    ACTION_SCHEMA,
    TraceError,
    classify_command,
    emit_event,
    main,
    read_trace,
)


class TestActionSchema(unittest.TestCase):
    def test_closed_action_set(self):
        """Every action in the schema is a known event."""
        expected = {
            "task_started", "context_read",
            "plan_drafted", "plan_finalized", "plan_reviewed",
            "code_changed", "code_compiled", "test_run",
            "pr_created", "pr_merged", "branch_deleted",
            "handoff_enqueued", "writeback",
            "review_verdict",
            "phase_completed", "escalate_request", "retry_attempt",
            "iteration_completed", "blocked_set", "blocked_cleared",
            "gate_bypass_set", "gate_bypass_cleared",
            "prod_op_approved", "prod_op_executed",
            "hard_gates_run",
        }
        self.assertEqual(set(ACTION_SCHEMA.keys()), expected)

    def test_every_action_has_required_fields(self):
        for action, fields in ACTION_SCHEMA.items():
            self.assertIsInstance(fields, list, f"{action}: fields must be a list")
            self.assertGreater(len(fields), 0,
                               f"{action}: must declare at least one required field")

    def test_pr_created_carries_url_and_branch(self):
        self.assertIn("url", ACTION_SCHEMA["pr_created"])
        self.assertIn("source_branch", ACTION_SCHEMA["pr_created"])

    def test_gate_bypass_carries_expiry(self):
        self.assertIn("expires_at", ACTION_SCHEMA["gate_bypass_set"])


class TestHumanOnlyActions(unittest.TestCase):
    """`gate_bypass_*` and `prod_op_approved` are the human escape hatch and the
    human go-ahead. If an agent can emit either, it can waive a failing gate or
    authorise a production operation, and every gate downstream is decoration."""

    HUMAN_ONLY = ("gate_bypass_set", "gate_bypass_cleared", "prod_op_approved")

    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="tw-")
        self.data = {
            "gate": "G6", "reason": "a reason long enough to be one",
            "by": "someone", "evidence": "HUM-1", "expires_at": "2099-01-01",
        }
        self.prod = {
            "operation": "prod_ddl", "by": "someone", "reason": "a reason long enough",
            "ticket": "OPS-1", "expires_at": "2099-01-01",
        }

    def test_a_human_may_set_a_bypass(self):
        ev = emit_event(self.ws, "P7", "human", "gate_bypass_set", self.data)
        self.assertEqual(ev["actor"], "human")

    def test_an_agent_may_not_mint_a_bypass(self):
        for actor in ("dev", "dev-debug", "test", "review", "orchestrator", "plan"):
            for action in self.HUMAN_ONLY:
                with self.subTest(actor=actor, action=action):
                    with self.assertRaises(TraceError):
                        emit_event(self.ws, "P7", actor, action, self.data)

    def test_an_agent_may_not_approve_a_prod_op(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P7", "dev", "prod_op_approved", self.prod)

    def test_expires_at_must_be_a_date(self):
        for junk in ("zzz", "9999-99-99", "2099-13-45", "soon", "2099-1-1"):
            with self.subTest(expires_at=junk):
                with self.assertRaises(TraceError):
                    emit_event(self.ws, "P7", "human", "gate_bypass_set",
                               dict(self.data, expires_at=junk))

    def test_expires_at_must_not_be_in_the_past(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P7", "human", "gate_bypass_set",
                       dict(self.data, expires_at="2020-01-01"))
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P7", "human", "prod_op_approved",
                       dict(self.prod, expires_at="2020-01-01"))

    def test_a_date_expiry_is_accepted(self):
        ev = emit_event(self.ws, "P7", "human", "prod_op_approved", self.prod)
        self.assertEqual(ev["data"]["expires_at"], "2099-01-01")


class TestClassifyCommand(unittest.TestCase):
    """Command-shape classification: what the command *is*, not what it returns."""

    def test_pytest_is_test_run(self):
        self.assertEqual(classify_command("uv run pytest tests/ -q"), "test_run")

    def test_unittest_is_test_run(self):
        self.assertEqual(classify_command("python3 -m unittest discover"), "test_run")

    def test_ruff_is_code_compiled(self):
        self.assertEqual(classify_command("uv run ruff check ."), "code_compiled")

    def test_mypy_is_code_compiled(self):
        self.assertEqual(classify_command("uv run mypy src/"), "code_compiled")

    def test_pyright_is_code_compiled(self):
        self.assertEqual(classify_command("pyright --project ."), "code_compiled")

    def test_flake8_is_code_compiled(self):
        self.assertEqual(classify_command("flake8 src/"), "code_compiled")

    def test_go_test_is_test_run(self):
        self.assertEqual(classify_command("go test ./..."), "test_run")

    def test_go_build_is_code_compiled(self):
        self.assertEqual(classify_command("go build ./..."), "code_compiled")

    def test_bare_pytest_is_test_run(self):
        self.assertEqual(classify_command("pytest"), "test_run")

    def test_ambiguous_command_returns_none(self):
        """Ambiguous shapes are not judged — leave to G14."""
        for cmd in ("make check", "tox", "./scripts/ci.sh", "git push origin main"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(classify_command(cmd))

    def test_pytest_cov_is_not_pytest(self):
        """Path-component match: `pytest-cov` is not `pytest`."""
        self.assertIsNone(classify_command("pytest-cov --help"))

    def test_env_prefix_is_skipped(self):
        """`FOO=1 ruff check .` classifies as `ruff`, not `FOO=1`."""
        self.assertEqual(classify_command("FOO=1 ruff check ."), "code_compiled")
        self.assertEqual(classify_command("PATH=/usr/bin pytest tests/"), "test_run")

    def test_timeout_wrapper_is_skipped(self):
        self.assertEqual(classify_command("timeout 30 pytest tests/"), "test_run")

    def test_bare_go_is_not_test_run(self):
        """Bare `go` is not a test runner; `go test` is."""
        self.assertIsNone(classify_command("go"))
        self.assertEqual(classify_command("go test ./..."), "test_run")


class TestPairingValidation(unittest.TestCase):
    """Action label must match command shape — wrong pairings refused at the door."""

    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="tw-pair-")

    def _lint_test_run_data(self):
        return {
            "cmd": "uv run ruff check .",
            "exit_code": 0,
            "log_path": "task/ruff.log",
            "test_count": 1,
            "failed_count": 0,
        }

    def test_lint_cmd_as_test_run_is_refused(self):
        with self.assertRaises(TraceError) as ctx:
            emit_event(self.ws, "P2", "dev", "test_run", self._lint_test_run_data())
        self.assertIn("code_compiled", str(ctx.exception))

    def test_mypy_cmd_as_test_run_is_refused(self):
        data = dict(self._lint_test_run_data(), cmd="uv run mypy src/")
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P2", "dev", "test_run", data)

    def test_pyright_cmd_as_test_run_is_refused(self):
        data = dict(self._lint_test_run_data(), cmd="pyright --project .")
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P2", "dev", "test_run", data)

    def test_lint_cmd_with_nonzero_test_count_is_still_refused(self):
        """Classification is by command shape, not test_count."""
        data = self._lint_test_run_data()
        data["test_count"] = 42  # lie about it — still refused
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P2", "dev", "test_run", data)

    def test_env_prefix_lint_as_test_run_is_refused(self):
        """`FOO=1 ruff check .` is still a lint command."""
        data = dict(self._lint_test_run_data(), cmd="FOO=1 ruff check .")
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P2", "dev", "test_run", data)

    def test_lint_as_code_compiled_succeeds(self):
        data = {"issue_key": "QUANT-900", "status": "ok", "tool": "ruff",
                "exit_code": 0}
        ev = emit_event(self.ws, "P2", "dev", "code_compiled", data)
        self.assertEqual(ev["action"], "code_compiled")
        self.assertNotIn("test_count", ev["data"])

    def test_pytest_as_code_compiled_is_refused(self):
        """Reverse pairing: a test runner recorded as code_compiled."""
        data = {"issue_key": "QUANT-900", "status": "ok", "tool": "pytest",
                "exit_code": 0}
        with self.assertRaises(TraceError) as ctx:
            emit_event(self.ws, "P2", "dev", "code_compiled", data)
        self.assertIn("test_run", str(ctx.exception))

    def test_pytest_with_zero_count_accepted(self):
        """Honest 0 is a fact — G14 judges it, the writer records it."""
        data = {
            "issue_key": "QUANT-900",
            "cmd": "uv run pytest tests/unit/test_nothing.py -q",
            "exit_code": 5,
            "log_path": "task/pytest.log",
            "test_count": 0,
            "failed_count": 0,
        }
        ev = emit_event(self.ws, "P2", "dev", "test_run", data)
        self.assertEqual(ev["action"], "test_run")
        self.assertEqual(ev["data"]["test_count"], 0)

    def test_pytest_with_tests_succeeds(self):
        data = {
            "issue_key": "QUANT-900",
            "cmd": "uv run pytest tests/unit/test_real.py -q",
            "exit_code": 0,
            "log_path": "task/pytest.log",
            "test_count": 5,
            "failed_count": 0,
        }
        ev = emit_event(self.ws, "P2", "dev", "test_run", data)
        self.assertEqual(ev["action"], "test_run")
        self.assertEqual(ev["data"]["test_count"], 5)

    def test_make_check_as_test_run_accepted(self):
        """Ambiguous command shapes are not judged."""
        data = {
            "issue_key": "QUANT-900",
            "cmd": "make check",
            "exit_code": 0,
            "log_path": "task/make.log",
            "test_count": 3,
            "failed_count": 0,
        }
        ev = emit_event(self.ws, "P2", "dev", "test_run", data)
        self.assertEqual(ev["action"], "test_run")

    def test_non_integer_test_count_refused(self):
        """Malformed evidence: `test_count: true` is not an integer."""
        for bad in (True, False, 3.9, "3", None):
            with self.subTest(test_count=bad):
                data = {
                    "cmd": "pytest",
                    "exit_code": 0,
                    "log_path": "t.log",
                    "test_count": bad,
                    "failed_count": 0,
                }
                with self.assertRaises(TraceError):
                    emit_event(self.ws, "P2", "dev", "test_run", data)


class TestIssueIdentityAtWriteTime(unittest.TestCase):
    """The key is decided when the event is written, never guessed later.

    One trace holds every issue that ran in a workspace. An event that does
    not say which issue it belongs to cannot be told apart at read time, and
    the guess that replaced the statement graded ZZZ-2 against AAA-1's answer
    sheet. So the writer refuses instead.
    """

    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="tw-ident-")

    def _test_run(self, **extra):
        d = {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
             "test_count": 1, "failed_count": 0}
        d.update(extra)
        return d

    def test_no_issue_is_refused(self):
        with self.assertRaises(TraceError) as ctx:
            emit_event(self.ws, "P2", "dev", "test_run", self._test_run())
        self.assertIn("names no issue", str(ctx.exception))

    def test_a_per_issue_file_is_not_an_answer(self):
        """The guess that used to fill this in picked whichever issue had been
        touched most recently. With one file per issue that guess would not
        merely misread the event, it would file it under the wrong issue, so
        it is gone: a neighbour's trace is not a statement about this one."""
        emit_event(self.ws, "P0", "dev", "task_started",
                   {"issue_key": "AAA-1", "agent": "dev", "role": "dev"})
        with self.assertRaises(TraceError) as ctx:
            emit_event(self.ws, "P3", "dev", "test_run", self._test_run())
        self.assertIn("names no issue", str(ctx.exception))

    def test_issue_key_says_it(self):
        ev = emit_event(self.ws, "P2", "dev", "test_run",
                        self._test_run(issue_key="QUANT-34"))
        self.assertEqual(ev["data"]["issue_key"], "QUANT-34")

    def test_issue_id_is_a_statement_too(self):
        ev = emit_event(self.ws, "P2", "dev", "test_run",
                        self._test_run(issue_id="01a17010-af9c-7e58-ad80-094aa4ce41e7"))
        self.assertEqual(ev["data"]["issue_id"], "01a17010-af9c-7e58-ad80-094aa4ce41e7")

    def test_the_env_names_it_for_the_whole_run(self):
        os.environ["QUANT_ISSUE_KEY"] = "QUANT-34"
        try:
            ev = emit_event(self.ws, "P2", "dev", "test_run", self._test_run())
            self.assertEqual(ev["action"], "test_run")
        finally:
            del os.environ["QUANT_ISSUE_KEY"]

    def test_an_authority_event_carries_no_issue(self):
        """A waiver is a decision about the workspace. Tagging it with an
        issue hides it from the reader that has to honour it."""
        data = {"gate": "G6", "reason": "a reason long enough to be one",
                "by": "someone", "evidence": "HUM-1", "expires_at": "2099-01-01",
                "issue_key": "QUANT-34"}
        with self.assertRaises(TraceError) as ctx:
            emit_event(self.ws, "P7", "human", "gate_bypass_set", data)
        self.assertIn("must not carry issue_key", str(ctx.exception))

    def test_an_authority_event_without_one_is_written(self):
        ev = emit_event(self.ws, "P7", "human", "gate_bypass_set",
                        {"gate": "G6", "reason": "a reason long enough to be one",
                         "by": "someone", "evidence": "HUM-1",
                         "expires_at": "2099-01-01"})
        self.assertEqual(ev["action"], "gate_bypass_set")

    def test_a_mislabel_still_reports_the_label_not_the_identity(self):
        """The more specific complaint must not be masked by 'names no issue'."""
        with self.assertRaises(TraceError) as ctx:
            emit_event(self.ws, "P2", "dev", "test_run",
                       self._test_run(cmd="uv run ruff check ."))
        self.assertIn("code_compiled", str(ctx.exception))



if __name__ == "__main__":
    unittest.main()


class TestMigrateMixedIdentity(unittest.TestCase):
    """AC4: one issue speaks both identity spellings — task_started carries the
    identifier, writebacks carry the UUID.  Migration must bridge them through
    the issue's context doc, or the same issue is split across files and a read
    under one spelling cannot see the other half."""

    def setUp(self):
        self._tmpdir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self._tmpdir, ignore_errors=True)
        self._ws = self._tmpdir / "ws"
        (self._ws / ".multica" / "task").mkdir(parents=True)
        ctx = self._tmpdir / "issue-context"
        ctx.mkdir()
        (ctx / "QUANT-34.json").write_text(json.dumps({
            "issue": {"key": "QUANT-34", "id": "uuid-34"},
        }), encoding="utf-8")
        env = mock.patch.dict(os.environ, {"QUANT_CONTEXT_DIR": str(ctx)})
        env.start()
        self.addCleanup(env.stop)

    def _write_shared(self, events):
        path = self._ws / ".multica" / "task" / "execution_trace.jsonl"
        with path.open("w", encoding="utf-8") as f:
            for i, ev in enumerate(events, 1):
                ev = dict(ev)
                ev["seq"] = i
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    @staticmethod
    def _events():
        return [
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": "x.py", "diff_stat": "1 +1"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "pr_url", "value": "https://x/pr/1",
                      "target": "multica", "issue_id": "uuid-34"}},
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "pr_url", "value": "https://x/pr/2",
                      "target": "multica", "issue_id": "BBB-2"}},
        ]

    def test_mixed_identity_groups_into_one_file(self):
        self._write_shared(self._events())
        self.assertEqual(main(["migrate", "--workspace", str(self._ws)]), 0)
        traces = self._ws / ".multica" / "task" / "execution_traces"
        self.assertEqual(sorted(p.name for p in traces.glob("*.jsonl")),
                         ["BBB-2.jsonl", "QUANT-34.jsonl"],
                         "one issue, one file — identity spellings must not split")
        self.assertEqual(len(read_events(self._ws, issue_key="QUANT-34")), 3,
                         "window events + UUID writebacks belong to QUANT-34")
        self.assertEqual(len(read_events(self._ws, issue_key="uuid-34")), 3,
                         "a read under the UUID spelling must see the same events")
        self.assertEqual(len(read_events(self._ws, issue_key="BBB-2")), 2)
        self.assertTrue((self._ws / ".multica" / "task" / "execution_trace.jsonl").is_file(),
                        "AC4: the shared file is preserved as fallback")

    def test_re_migrate_consolidates_split_artifacts(self):
        """A file left under the UUID spelling by an unbridged run is the same
        issue — a re-run must consolidate it, not leave it beside the key."""
        traces = self._ws / ".multica" / "task" / "execution_traces"
        traces.mkdir(parents=True)
        (traces / "uuid-34.jsonl").write_text(
            json.dumps({"action": "writeback", "actor": "dev", "phase": "P7",
                        "data": {"field": "pr_url", "value": "stale",
                                 "target": "multica", "issue_id": "uuid-34"}},
                       ensure_ascii=False) + "\n", encoding="utf-8")
        self._write_shared(self._events())
        self.assertEqual(main(["migrate", "--workspace", str(self._ws)]), 0)
        self.assertFalse((traces / "uuid-34.jsonl").exists(),
                         "the UUID-named split artifact is superseded")
        # The alias file's unique event ("stale" writeback) is merged in,
        # not lost.  3 shared QUANT-34 events + 1 alias event = 4.
        self.assertEqual(len(read_trace(traces / "QUANT-34.jsonl")), 4)

    def test_uuid_window_spelling_groups_key_events(self):
        """The bridge must work in both directions: a window opened under the
        UUID still collects identifier-spelled events."""
        self._write_shared([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "uuid-34", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "pr_url", "value": "https://x/pr/1",
                      "target": "multica", "issue_id": "QUANT-34"}},
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": "y.py", "diff_stat": "2 +0"}},
        ])
        self.assertEqual(main(["migrate", "--workspace", str(self._ws)]), 0)
        traces = self._ws / ".multica" / "task" / "execution_traces"
        self.assertEqual(sorted(p.name for p in traces.glob("*.jsonl")),
                         ["QUANT-34.jsonl"])
        self.assertEqual(len(read_events(self._ws, issue_key="uuid-34")), 3)

    def test_duplicate_docs_name_file_by_identifier(self):
        """One issue may carry a doc per spelling (a UUID-named doc whose key
        is the UUID, plus the identifier-named one).  They are the same issue:
        one file, named by the identifier — not by whichever doc sorts first."""
        ctx = Path(os.environ["QUANT_CONTEXT_DIR"])
        uuid = "00000000-0000-4000-8000-000000000001"
        (ctx / f"{uuid}.json").write_text(json.dumps({
            "issue": {"key": uuid, "id": uuid},
        }), encoding="utf-8")
        (ctx / "QUANT-34.json").write_text(json.dumps({
            "issue": {"key": "QUANT-34", "id": uuid},
        }), encoding="utf-8")
        self._write_shared([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "pr_url", "value": "https://x/pr/1",
                      "target": "multica", "issue_id": uuid}},
        ])
        self.assertEqual(main(["migrate", "--workspace", str(self._ws)]), 0)
        traces = self._ws / ".multica" / "task" / "execution_traces"
        self.assertEqual([p.name for p in traces.glob("*.jsonl")],
                         ["QUANT-34.jsonl"])
        self.assertEqual(len(read_events(self._ws, issue_key=uuid)), 2)

    def test_re_migrate_merges_never_clobbers(self):
        """Re-migration must merge with existing per-issue events, not
        overwrite.  Events emitted into per-issue files since the last
        migration (review verdicts, test results) survive a re-run."""
        self._write_shared(self._events())
        self.assertEqual(main(["migrate", "--workspace", str(self._ws)]), 0)
        traces = self._ws / ".multica" / "task" / "execution_traces"
        before = read_trace(traces / "QUANT-34.jsonl")
        self.assertEqual(len(before), 3)
        # Simulate post-migration evidence written directly to per-issue file.
        post = {"action": "review_verdict", "actor": "review", "phase": "P6",
                "seq": 99,
                "data": {"verdict": "pass", "comment_id": "c-1"}}
        with (traces / "QUANT-34.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(post, ensure_ascii=False) + "\n")
        # Re-migrate: must not destroy the post-migration event.
        self.assertEqual(main(["migrate", "--workspace", str(self._ws)]), 0)
        after = read_trace(traces / "QUANT-34.jsonl")
        self.assertEqual(len(after), 4,
                         "re-migration must merge, not overwrite")
        actions = [e["action"] for e in after]
        self.assertIn("review_verdict", actions,
                      "post-migration evidence must survive re-migration")
        # No duplicates: shared events must not be duplicated on merge.
        self.assertEqual(actions.count("task_started"), 1)
        self.assertEqual(actions.count("code_changed"), 1)
        self.assertEqual(actions.count("writeback"), 1)

    def test_migrate_sorts_by_ts_before_renumbering(self):
        """Merged events must be sorted by ts before seq renumbering so
        seq reflects chronological order (G2/G18 compare seq as time)."""
        self._write_shared([
            {"ts": "2026-01-01T10:00:00Z",
             "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"}},
            {"ts": "2026-01-01T10:05:00Z",
             "action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": "a.py", "diff_stat": "1 +0"}},
        ])
        self.assertEqual(main(["migrate", "--workspace", str(self._ws)]), 0)
        traces = self._ws / ".multica" / "task" / "execution_traces"
        # Simulate a post-migration event with EARLIER ts written directly.
        early = {"ts": "2026-01-01T09:00:00Z",
                 "action": "review_verdict", "actor": "review", "phase": "P6",
                 "data": {"verdict": "pass", "comment_id": "c-early"}}
        with (traces / "QUANT-34.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(early, ensure_ascii=False) + "\n")
        # Re-migrate: events must be sorted by ts (early event first)
        self.assertEqual(main(["migrate", "--workspace", str(self._ws)]), 0)
        events = read_trace(traces / "QUANT-34.jsonl")
        self.assertEqual(len(events), 3)
        # Sort order: review_verdict (09:00) → task_started (10:00) → code_changed (10:05)
        self.assertEqual(events[0]["action"], "review_verdict")
        self.assertEqual(events[0]["seq"], 1)
        self.assertEqual(events[1]["action"], "task_started")
        self.assertEqual(events[1]["seq"], 2)
        self.assertEqual(events[2]["action"], "code_changed")
        self.assertEqual(events[2]["seq"], 3)


if __name__ == "__main__":
    unittest.main()
