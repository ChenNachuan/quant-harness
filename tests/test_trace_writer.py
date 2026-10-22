"""Unit tests for tools/trace_writer.py — closed action set and required fields."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools.trace_writer import (  # noqa: E402
    ACTION_SCHEMA,
    TraceError,
    classify_command,
    emit_event,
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

    def test_unknown_command_raises(self):
        with self.assertRaises(TraceError):
            classify_command("git push origin main")

    def test_pytest_cov_is_not_pytest(self):
        """Path-component match: `pytest-cov` is not `pytest`."""
        with self.assertRaises(TraceError):
            classify_command("pytest-cov --help")


class TestLintNotTestRun(unittest.TestCase):
    """A lint command must never be recorded as test_run — G14's root cause."""

    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="tw-lint-")

    def _lint_test_run_data(self):
        return {
            "cmd": "uv run ruff check .",
            "exit_code": 0,
            "log_path": "task/ruff.log",
            "test_count": 0,
            "failed_count": 0,
        }

    def test_lint_cmd_as_test_run_is_refused(self):
        with self.assertRaises(TraceError) as ctx:
            emit_event(self.ws, "P2", "dev", "test_run", self._lint_test_run_data())
        self.assertIn("code_compiled", str(ctx.exception))

    def test_lint_cmd_with_nonzero_test_count_is_still_refused(self):
        """Classification is by command shape, not test_count."""
        data = self._lint_test_run_data()
        data["test_count"] = 42  # lie about it — still refused
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P2", "dev", "test_run", data)

    def test_lint_as_code_compiled_succeeds(self):
        data = {"status": "ok", "tool": "ruff", "exit_code": 0}
        ev = emit_event(self.ws, "P2", "dev", "code_compiled", data)
        self.assertEqual(ev["action"], "code_compiled")
        self.assertNotIn("test_count", ev["data"])

    def test_pytest_with_zero_count_still_test_run(self):
        """test_count=0 + pytest → still test_run (G14 will refuse it)."""
        data = {
            "cmd": "uv run pytest tests/unit/test_nothing.py -q",
            "exit_code": 5,
            "log_path": "task/pytest.log",
            "test_count": 0,
            "failed_count": 0,
        }
        with self.assertRaises(TraceError) as ctx:
            emit_event(self.ws, "P2", "dev", "test_run", data)
        # Refused because test_count=0, NOT because of command shape
        self.assertIn("test_count", str(ctx.exception))
        self.assertNotIn("command shape", str(ctx.exception))

    def test_pytest_with_tests_succeeds(self):
        data = {
            "cmd": "uv run pytest tests/unit/test_real.py -q",
            "exit_code": 0,
            "log_path": "task/pytest.log",
            "test_count": 5,
            "failed_count": 0,
        }
        ev = emit_event(self.ws, "P2", "dev", "test_run", data)
        self.assertEqual(ev["action"], "test_run")
        self.assertEqual(ev["data"]["test_count"], 5)


if __name__ == "__main__":
    unittest.main()
