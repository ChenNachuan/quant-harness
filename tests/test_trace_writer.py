"""Unit tests for tools/trace_writer.py — closed action set, required fields,
and command-shape pairing rules."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools.trace_writer import (  # noqa: E402
    ACTION_SCHEMA, STATIC_CHECKERS, TEST_RUNNERS, TraceError,
    _extract_tool_token, emit_event,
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


class TestCommandShapePairing(unittest.TestCase):
    """The action label must match the command shape. A lint command recorded
    as test_run is a mislabel; a pytest run recorded as code_compiled is the
    reverse mislabel. Ambiguous commands (make check) are left to G14."""

    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="tw-pair-")

    def _test_run(self, cmd, test_count=1):
        return {
            "cmd": cmd, "exit_code": 0, "log_path": "t.log",
            "test_count": test_count, "failed_count": 0,
        }

    def _code_compiled(self, tool, status="clean", exit_code=0):
        return {"status": status, "tool": tool, "exit_code": exit_code}

    # ── test_run + static checker → reject ────────────────────────────────

    def test_ruff_as_test_run_is_refused(self):
        """Main hole: ruff check with test_count=1 must be refused."""
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "test_run",
                       self._test_run("uv run ruff check .", test_count=1))

    def test_ruff_as_test_run_count0_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "test_run",
                       self._test_run("uv run ruff check .", test_count=0))

    def test_mypy_as_test_run_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "test_run",
                       self._test_run("mypy src/", test_count=5))

    def test_pyright_as_test_run_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "test_run",
                       self._test_run("pyright", test_count=1))

    def test_flake8_as_test_run_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "test_run",
                       self._test_run("python -m flake8 .", test_count=1))

    # ── pytest collecting 0 → accept (honest 0) ───────────────────────────

    def test_pytest_zero_collected_is_accepted(self):
        """An honest 0 is a fact: the run happened. G14 judges the outcome."""
        ev = emit_event(self.ws, "P3", "dev", "test_run",
                        self._test_run("pytest tests/", test_count=0))
        self.assertEqual(ev["action"], "test_run")

    # ── ruff as code_compiled → accept ────────────────────────────────────

    def test_ruff_as_code_compiled_is_accepted(self):
        ev = emit_event(self.ws, "P3", "test", "code_compiled",
                        self._code_compiled("ruff", status="clean"))
        self.assertEqual(ev["action"], "code_compiled")
        self.assertNotIn("test_count", ev["data"])

    # ── pytest as code_compiled → reject ──────────────────────────────────

    def test_pytest_as_code_compiled_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "code_compiled",
                       self._code_compiled("pytest"))

    def test_unittest_as_code_compiled_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "code_compiled",
                       self._code_compiled("unittest"))

    # ── ambiguous commands → accept (don't guess) ─────────────────────────

    def test_make_check_as_test_run_is_accepted(self):
        """Ambiguous: hand to G14, don't refuse at the door."""
        ev = emit_event(self.ws, "P3", "dev", "test_run",
                        self._test_run("make check", test_count=3))
        self.assertEqual(ev["action"], "test_run")

    def test_tox_as_test_run_is_accepted(self):
        ev = emit_event(self.ws, "P3", "dev", "test_run",
                        self._test_run("tox", test_count=10))
        self.assertEqual(ev["action"], "test_run")

    def test_ci_script_as_test_run_is_accepted(self):
        ev = emit_event(self.ws, "P3", "dev", "test_run",
                        self._test_run("./scripts/ci.sh", test_count=42))
        self.assertEqual(ev["action"], "test_run")

    # ── non-integer test_count → reject (malformed evidence) ──────────────

    def test_boolean_test_count_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "test_run",
                       self._test_run("pytest", test_count=True))

    def test_string_test_count_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "test_run",
                       self._test_run("pytest", test_count="3"))

    def test_float_test_count_is_refused(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P3", "dev", "test_run",
                       self._test_run("pytest", test_count=3.0))

    # ── tool token extraction ─────────────────────────────────────────────

    def test_extract_tool_token_strips_wrappers(self):
        self.assertEqual(_extract_tool_token("uv run ruff check ."), "ruff")
        self.assertEqual(_extract_tool_token("python -m mypy src/"), "mypy")
        self.assertEqual(_extract_tool_token("python3 -m pytest tests/"), "pytest")
        self.assertEqual(_extract_tool_token("timeout 30 pytest -q"), "pytest")
        self.assertEqual(_extract_tool_token("nice ruff format ."), "ruff")
        self.assertEqual(_extract_tool_token("ruff check ."), "ruff")
        self.assertEqual(_extract_tool_token("make check"), "make")
        self.assertEqual(_extract_tool_token(""), "")

    def test_tables_are_disjoint(self):
        self.assertFalse(TEST_RUNNERS & STATIC_CHECKERS)


if __name__ == "__main__":
    unittest.main()
