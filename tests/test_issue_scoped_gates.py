"""Tests for per-issue trace core, G2 status_done, and G10 multi-PR crash fix."""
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
    read_events,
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


class TestPerIssueTrace(_CtxDocMixin, unittest.TestCase):
    """Per-issue trace files replace shared-trace post-hoc filtering."""

    def test_trace_path_shared(self):
        from tools.trace_writer import trace_path
        p = trace_path(self._ws)
        self.assertEqual(p.name, "execution_trace.jsonl")

    def test_trace_path_per_issue(self):
        from tools.trace_writer import trace_path
        p = trace_path(self._ws, "QUANT-34")
        self.assertEqual(p.name, "QUANT-34.jsonl")
        self.assertEqual(p.parent.name, "execution_traces")

    def test_trace_path_sanitises_key(self):
        from tools.trace_writer import trace_path
        p = trace_path(self._ws, "a/b:c")
        self.assertNotIn("/", p.name)
        self.assertNotIn(":", p.name)

    def test_emit_writes_per_issue_file(self):
        from tools.trace_writer import emit_event, trace_path
        ev = emit_event(self._ws, "M-1", "dev", "task_started",
                        {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"},
                        issue_key="QUANT-34")
        self.assertEqual(ev["seq"], 1)
        p = trace_path(self._ws, "QUANT-34")
        self.assertTrue(p.is_file())

    def test_read_events_per_issue(self):
        from tools.trace_writer import emit_event
        emit_event(self._ws, "M-1", "dev", "task_started",
                   {"issue_key": "QUANT-34", "agent": "dev", "role": "dev"},
                   issue_key="QUANT-34")
        emit_event(self._ws, "M-1", "dev", "task_started",
                   {"issue_key": "QUANT-30", "agent": "dev", "role": "dev"},
                   issue_key="QUANT-30")
        events = read_events(self._ws, issue_key="QUANT-34")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["data"]["issue_key"], "QUANT-34")

    def test_migrate_partitions_shared_trace(self):
        from tools.trace_writer import trace_path
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            {"seq": 1, "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "AAA-1"}},
            {"seq": 2, "action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
            {"seq": 3, "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2"}},
            {"seq": 4, "action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ]
        shared.write_text("\n".join(json.dumps(e) for e in lines) + "\n")
        import subprocess
        r = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "trace_writer.py"),
             "migrate", "--workspace", self._ws],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        aaa = read_events(self._ws, issue_key="AAA-1")
        bbb = read_events(self._ws, issue_key="BBB-2")
        self.assertEqual(len(aaa), 2)
        self.assertEqual(len(bbb), 2)

    def test_migrate_identity_events_to_own_bucket(self):
        from tools.trace_writer import trace_path
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            {"seq": 1, "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "AAA-1"}},
            {"seq": 2, "action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "x", "target": "m",
                      "issue_id": "uuid-34"}},
        ]
        shared.write_text("\n".join(json.dumps(e) for e in lines) + "\n")
        import subprocess
        r = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "trace_writer.py"),
             "migrate", "--workspace", self._ws],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        wb = read_events(self._ws, issue_key="uuid-34")
        self.assertEqual(len(wb), 1)

    def test_migrate_identity_less_to_current_window(self):
        from tools.trace_writer import trace_path
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            {"seq": 1, "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "AAA-1"}},
            {"seq": 2, "action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
            {"seq": 3, "action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "pass"}},
        ]
        shared.write_text("\n".join(json.dumps(e) for e in lines) + "\n")
        import subprocess
        r = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "trace_writer.py"),
             "migrate", "--workspace", self._ws],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        aaa = read_events(self._ws, issue_key="AAA-1")
        self.assertEqual(len(aaa), 3, "identity-less events go to current window")

    def test_migrate_identity_bearing_sets_window(self):
        """Fix 1: identity-bearing events (not just task_started) open the
        window so subsequent identity-less events land in the right bucket."""
        from tools.trace_writer import trace_path
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            {"seq": 1, "action": "writeback", "actor": "dev", "phase": "P7",
             "data": {"field": "note", "value": "x", "target": "m",
                      "issue_id": "QUANT-34"}},
            {"seq": 2, "action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "p", "exit_code": 0, "log_path": "t.log",
                      "test_count": 1, "failed_count": 0}},
            {"seq": 3, "action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
        ]
        shared.write_text("\n".join(json.dumps(e) for e in lines) + "\n")
        import subprocess
        r = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "trace_writer.py"),
             "migrate", "--workspace", self._ws],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        q34 = read_events(self._ws, issue_key="QUANT-34")
        self.assertEqual(len(q34), 3,
                         f"identity-bearing event should set window, got {len(q34)}")

    def test_emit_derives_issue_key_from_data(self):
        """Fix 2: emit routes on data.issue_id when --issue is not passed."""
        from tools.trace_writer import emit_event, trace_path
        ev = emit_event(self._ws, "P7", "dev", "writeback",
                        {"field": "note", "value": "x", "target": "m",
                         "issue_id": "QUANT-34"})
        p = trace_path(self._ws, "QUANT-34")
        self.assertTrue(p.is_file(), "emit should derive issue_key from data.issue_id")

    def test_emit_canonicalizes_uuid(self):
        """Fix 3: emit --issue <uuid> writes to identifier-named file."""
        from tools.trace_writer import emit_event, trace_path
        # Create alias bridge
        ctx = self._tmpdir / "issue-context"
        (ctx / "QUANT-34.json").write_text(json.dumps(
            {"issue": {"key": "QUANT-34", "id": "uuid-34"}}), encoding="utf-8")
        ev = emit_event(self._ws, "P7", "dev", "writeback",
                        {"field": "note", "value": "x", "target": "m",
                         "issue_id": "uuid-34"},
                        issue_key="uuid-34")
        canonical = trace_path(self._ws, "QUANT-34")
        self.assertTrue(canonical.is_file(),
                        "UUID emit should canonicalize to identifier-named file")
        orphan = trace_path(self._ws, "uuid-34")
        self.assertFalse(orphan.is_file(), "no UUID-named orphan file")

    def test_read_events_fallback_to_shared(self):
        """read_events sweeps matching events from shared when per-issue file doesn't exist,
        and refuses to leak another issue's events when nothing matches."""
        from tools.trace_writer import trace_path
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text(json.dumps(
            {"seq": 1, "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "AAA-1"}}) + "\n")
        events = read_events(self._ws, issue_key="AAA-1")
        self.assertEqual(len(events), 1, "sweeps matching issue from shared when per-issue missing")
        unmatched = read_events(self._ws, issue_key="NONEXISTENT")
        self.assertEqual(len(unmatched), 0, "must not leak another issue's shared events")

    def test_migrate_unscoped_only_truly_unscoped(self):
        """After fix 1, only events with no identity AND no window go to
        _unscoped. Previously 64 landed there; now just the truly unscoped."""
        from tools.trace_writer import trace_path
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            {"seq": 1, "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "AAA-1"}},
            {"seq": 2, "action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "p", "exit_code": 0, "log_path": "t.log",
                      "test_count": 1, "failed_count": 0}},
            {"seq": 3, "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2"}},
            {"seq": 4, "action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
            {"seq": 5, "action": "review_verdict", "actor": "review", "phase": "P4",
             "data": {"verdict": "approved", "reviewer": "review",
                      "findings_count": 0, "must_fix_count": 0}},
        ]
        shared.write_text("\n".join(json.dumps(e) for e in lines) + "\n")
        import subprocess
        r = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "trace_writer.py"),
             "migrate", "--workspace", self._ws],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        aaa = read_events(self._ws, issue_key="AAA-1")
        bbb = read_events(self._ws, issue_key="BBB-2")
        self.assertEqual(len(aaa), 2, "task_started + test_run for AAA-1")
        self.assertEqual(len(bbb), 3, "task_started + code_changed + review_verdict for BBB-2")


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
    """G5 counts only the current issue's iteration_completed.

    With per-issue traces, scoping happens at read_events() time. The gate
    receives pre-scoped events — only the current issue's rounds."""

    def test_current_issue_rounds_pass(self):
        from gates.g05_loop_breaker import check
        events = build([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "pass"}},
        ])
        result = check(events)
        self.assertTrue(result.passed, f"expected pass, got: {result.evidence}")

    def test_too_many_rounds_fails(self):
        from gates.g05_loop_breaker import check
        events = build([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 2, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 3, "verdict": "fail"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 4, "verdict": "fail"}},
        ])
        result = check(events)
        self.assertFalse(result.passed)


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
    """H5 check_loop_iteration and layer2_verdict work with pre-scoped events.

    With per-issue traces, scoping happens at read_events() time — gates
    receive only the current issue's events."""

    def test_current_issue_rounds_pass(self):
        from gates.finalize import check_loop_iteration
        events = build([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
            {"action": "iteration_completed", "actor": "dev", "phase": "P5",
             "data": {"round": 1, "verdict": "pass"}},
        ])
        result = check_loop_iteration(events, workspace=self._ws)
        self.assertTrue(result["passed"], f"expected pass: {result}")

    def test_layer2_uuid_writebacks_kept(self):
        """Writebacks with UUID issue_id are in the same per-issue file as
        task_started — they must survive to layer2."""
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

    def test_layer2_no_code_changed_returns_none(self):
        """Without code_changed in the current issue's events, layer2 is not
        needed and returns None."""
        from gates.finalize import layer2_verdict
        events = build([
            {"action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}},
        ])
        result = layer2_verdict(events)
        self.assertIsNone(result,
                          "no code_changed means no AC layer needed")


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
            # Subset, not equality: the bridge is issue-global, and one issue
            # may have several docs (one per spelling) — extra aliases from
            # sibling docs are correct, losing either spelling is not.
            self.assertLessEqual({str(issue["key"]), str(issue["id"])},
                                 _ctx_issue_mapping(str(issue["key"])))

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


class TestPerIssuePipeline(_CtxDocMixin, unittest.TestCase):
    """End-to-end: write events to per-issue files, read them back, and
    verify gates see only the current issue's events."""

    def test_pipeline_isolates_issues(self):
        from tools.trace_writer import emit_event
        # Issue A: task_started + test_run
        emit_event(self._ws, "M-1", "dev", "task_started",
                   {"issue_key": "AAA-1", "agent": "dev", "role": "dev"},
                   issue_key="AAA-1")
        emit_event(self._ws, "P3", "dev", "test_run",
                   {"cmd": "p", "exit_code": 0, "log_path": "t.log",
                    "test_count": 1, "failed_count": 0},
                   issue_key="AAA-1")
        # Issue B: task_started + code_changed
        emit_event(self._ws, "M-1", "dev", "task_started",
                   {"issue_key": "BBB-2", "agent": "dev", "role": "dev"},
                   issue_key="BBB-2")
        emit_event(self._ws, "P2", "dev", "code_changed",
                   {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}},
                   issue_key="BBB-2")
        # Read back: each issue sees only its own events
        aaa = read_events(self._ws, issue_key="AAA-1")
        bbb = read_events(self._ws, issue_key="BBB-2")
        self.assertEqual(len(aaa), 2)
        self.assertEqual(len(bbb), 2)
        self.assertTrue(all(e["data"].get("issue_key") == "AAA-1"
                            or e["action"] == "test_run" for e in aaa))
        self.assertTrue(all(e["data"].get("issue_key") == "BBB-2"
                            or e["action"] == "code_changed" for e in bbb))

    def test_read_events_shared_fallback(self):
        """Without issue_key, read_events reads the shared file."""
        from tools.trace_writer import trace_path
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text(json.dumps(
            {"seq": 1, "action": "task_started", "actor": "dev", "phase": "M-1",
             "data": {"issue_key": "AAA-1"}}) + "\n")
        events = read_events(self._ws)
        self.assertEqual(len(events), 1)

    def test_read_events_merges_authority_from_shared(self):
        """Authority events (prod_op/gate_bypass) have no issue identity and
        land in shared.  read_events must merge them into per-issue reads so
        G18 and apply_bypass can see them."""
        from tools.trace_writer import emit_event, trace_path
        # Per-issue file: normal evidence
        emit_event(self._ws, "M-1", "dev", "task_started",
                   {"issue_key": "AAA-1", "agent": "dev", "role": "dev"},
                   issue_key="AAA-1")
        emit_event(self._ws, "P3", "dev", "test_run",
                   {"cmd": "p", "exit_code": 0, "log_path": "t.log",
                    "test_count": 1, "failed_count": 0},
                   issue_key="AAA-1")
        # Authority events in shared (no issue identity)
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        auth = [
            {"seq": 1, "action": "prod_op_approved", "actor": "human",
             "phase": "P0",
             "data": {"operation": "backfill", "by": "human", "reason": "ok",
                      "ticket": "T-1", "expires_at": "2026-12-31"}},
            {"seq": 2, "action": "gate_bypass_set", "actor": "human",
             "phase": "P0",
             "data": {"gate": "G18", "reason": "ok", "by": "human",
                      "evidence": "e.log", "expires_at": "2026-12-31"}},
        ]
        with shared.open("w", encoding="utf-8") as f:
            for ev in auth:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        events = read_events(self._ws, issue_key="AAA-1")
        actions = [e["action"] for e in events]
        self.assertIn("task_started", actions)
        self.assertIn("test_run", actions)
        self.assertIn("prod_op_approved", actions,
                      "authority events from shared must be visible")
        self.assertIn("gate_bypass_set", actions,
                      "authority events from shared must be visible")
        self.assertEqual(len(events), 4)

    def test_read_events_sweeps_identity_from_shared(self):
        """Events with identity in shared (data.issue_key/issue_id) must be
        swept into per-issue reads even when a per-issue file exists."""
        from tools.trace_writer import emit_event, trace_path
        # Per-issue file: one event
        emit_event(self._ws, "M-1", "dev", "task_started",
                   {"issue_key": "AAA-1", "agent": "dev", "role": "dev"},
                   issue_key="AAA-1")
        # Shared: identity-bearing event for AAA-1 + one for BBB-2
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        with shared.open("w", encoding="utf-8") as f:
            f.write(json.dumps({"seq": 1, "ts": "2026-01-01T10:00:00Z",
                                "action": "writeback", "actor": "dev", "phase": "P7",
                                "data": {"field": "pr_url", "value": "https://x/pr/1",
                                         "target": "multica", "issue_id": "AAA-1"}}) + "\n")
            f.write(json.dumps({"seq": 2, "ts": "2026-01-01T11:00:00Z",
                                "action": "writeback", "actor": "dev", "phase": "P7",
                                "data": {"field": "pr_url", "value": "https://x/pr/2",
                                         "target": "multica", "issue_id": "BBB-2"}}) + "\n")
        events = read_events(self._ws, issue_key="AAA-1")
        actions = [e["action"] for e in events]
        # Should see: task_started (from per-issue) + writeback for AAA-1 (swept)
        self.assertEqual(len(events), 2,
                         "AAA-1 sees its own events from per-issue + shared")
        self.assertIn("writeback", actions,
                      "identity-bearing shared events must be swept in")
        # Should NOT see BBB-2's event
        for e in events:
            if e["action"] == "writeback":
                self.assertEqual(e["data"].get("issue_id"), "AAA-1")

    def test_read_events_sweeps_window_from_shared(self):
        """Identity-less events in shared (test_run, code_changed) within
        this issue's window must be swept into per-issue reads."""
        from tools.trace_writer import trace_path
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        with shared.open("w", encoding="utf-8") as f:
            # task_started opens window for AAA-1
            f.write(json.dumps({"seq": 1, "ts": "2026-01-01T10:00:00Z",
                                "action": "task_started", "actor": "dev", "phase": "M-1",
                                "data": {"issue_key": "AAA-1", "agent": "dev", "role": "dev"}}) + "\n")
            # Identity-less event inside window
            f.write(json.dumps({"seq": 2, "ts": "2026-01-01T10:01:00Z",
                                "action": "test_run", "actor": "dev", "phase": "P3",
                                "data": {"cmd": "p", "exit_code": 0, "log_path": "t.log",
                                         "test_count": 1, "failed_count": 0}}) + "\n")
            # Another issue's task_started closes AAA-1's window
            f.write(json.dumps({"seq": 3, "ts": "2026-01-01T11:00:00Z",
                                "action": "task_started", "actor": "dev", "phase": "M-1",
                                "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}}) + "\n")
            # Identity-less event in BBB-2's window — NOT AAA-1's
            f.write(json.dumps({"seq": 4, "ts": "2026-01-01T11:01:00Z",
                                "action": "code_changed", "actor": "dev", "phase": "P2",
                                "data": {"files": "x.py", "diff_stat": "1 +1"}}) + "\n")
        events = read_events(self._ws, issue_key="AAA-1")
        actions = [e["action"] for e in events]
        self.assertIn("test_run", actions,
                      "identity-less events in window must be swept in")
        self.assertNotIn("code_changed", actions,
                         "events from another issue's window must not appear")
        self.assertIn("task_started", actions)
        self.assertEqual(len(events), 2)

    def test_read_events_sorts_by_ts(self):
        """Merged per-issue + shared events must be sorted by ts so seq
        reflects chronological order (G2/G18 compare seq as time)."""
        from tools.trace_writer import emit_event, trace_path
        # Per-issue file: event with LATE ts (emitted post-migration)
        emit_event(self._ws, "P2", "dev", "code_changed",
                   {"files": "x.py", "diff_stat": "1 +1"},
                   issue_key="AAA-1")
        # Shared: event with EARLY ts (authority event)
        shared = trace_path(self._ws)
        shared.parent.mkdir(parents=True, exist_ok=True)
        with shared.open("w", encoding="utf-8") as f:
            f.write(json.dumps({"seq": 1, "ts": "2020-01-01T00:00:00Z",
                                "action": "prod_op_approved", "actor": "human", "phase": "P0",
                                "data": {"operation": "backfill", "by": "human", "reason": "ok",
                                         "ticket": "T-1", "expires_at": "2026-12-31"}}) + "\n")
        events = read_events(self._ws, issue_key="AAA-1")
        self.assertEqual(len(events), 2)
        # prod_op_approved has ts 2020, code_changed has ts now (2026+)
        # Sorted by ts: prod_op_approved first
        self.assertEqual(events[0]["action"], "prod_op_approved",
                         "earlier ts must sort first")
        self.assertEqual(events[1]["action"], "code_changed")
        # Seq renumbered chronologically: 1 for earliest, 2 for latest
        self.assertEqual(events[0]["seq"], 1)
        self.assertEqual(events[1]["seq"], 2)

    def test_authority_events_stay_in_shared(self):
        """Authority events (prod_op_approved, gate_bypass_set) stay in
        shared even when per-issue traces exist — they are global human
        decisions, and a waiver filed under one issue is invisible to the
        reader that has to honour it."""
        from tools.trace_writer import emit_event, trace_path
        # Create a per-issue file, so the routing has somewhere else to go
        emit_event(self._ws, "M-1", "dev", "task_started",
                   {"issue_key": "AAA-1", "agent": "dev", "role": "dev"},
                   issue_key="AAA-1")
        # Emit authority event with no issue key — must go to shared
        emit_event(self._ws, "P0", "human", "prod_op_approved",
                   {"operation": "backfill", "by": "human", "reason": "ok",
                    "ticket": "T-1", "expires_at": "2026-12-31"})
        shared = trace_path(self._ws)
        per_issue = trace_path(self._ws, "AAA-1")
        self.assertTrue(shared.is_file(), "authority event must land in shared")
        shared_events = [l for l in shared.read_text().strip().split("\n") if l]
        self.assertEqual(len(shared_events), 1)
        self.assertIn("prod_op_approved", shared_events[0])
        # Per-issue file should NOT have the authority event
        per_events = [l for l in per_issue.read_text().strip().split("\n") if l]
        self.assertEqual(len(per_events), 1)  # only task_started
        self.assertNotIn("prod_op_approved", per_events[0])

    def test_read_events_fallback_to_per_issue_when_shared_empty(self):
        """When shared is empty and no key is given, read_events falls back
        to per-issue files so derivation still works after migration."""
        from tools.trace_writer import emit_event, trace_path
        # Write events directly to per-issue file (no shared)
        emit_event(self._ws, "M-1", "dev", "task_started",
                   {"issue_key": "AAA-1", "agent": "dev", "role": "dev"},
                   issue_key="AAA-1")
        emit_event(self._ws, "P3", "dev", "test_run",
                   {"cmd": "p", "exit_code": 0, "log_path": "t.log",
                    "test_count": 1, "failed_count": 0},
                   issue_key="AAA-1")
        # Remove shared file if it exists
        shared = trace_path(self._ws)
        if shared.is_file():
            shared.unlink()
        # Read with no issue_key: should fall back to per-issue files
        events = read_events(self._ws)
        self.assertEqual(len(events), 2,
                         "fallback to per-issue files when shared is empty")
        actions = [e["action"] for e in events]
        self.assertIn("task_started", actions)
        self.assertIn("test_run", actions)


if __name__ == "__main__":
    unittest.main()
