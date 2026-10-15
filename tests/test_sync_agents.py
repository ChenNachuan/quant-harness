"""Unit tests for scripts/sync-agents.py — path rewriting and YAML reading."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

_spec = importlib.util.spec_from_file_location(
    "sync_agents", REPO_ROOT / "scripts" / "sync-agents.py"
)
sa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sa)


class TestRewriteHarnessPaths(unittest.TestCase):
    def test_rewrites_bin(self):
        self.assertEqual(sa.rewrite_harness_paths("run bin/ctx now"),
                         "run $HARNESS_ROOT/bin/ctx now")

    def test_rewrites_gates(self):
        self.assertEqual(sa.rewrite_harness_paths("call gates/verdict.py"),
                         "call $HARNESS_ROOT/gates/verdict.py")

    def test_rewrites_tools(self):
        self.assertEqual(sa.rewrite_harness_paths("tools/trace_writer.py"),
                         "$HARNESS_ROOT/tools/trace_writer.py")

    def test_idempotent(self):
        once = sa.rewrite_harness_paths("bin/ctx")
        twice = sa.rewrite_harness_paths(once)
        self.assertEqual(once, twice)

    def test_does_not_rewrite_inside_absolute_path(self):
        self.assertEqual(sa.rewrite_harness_paths("/usr/bin/ls"),
                         "/usr/bin/ls")

    def test_does_not_rewrite_prefixed_path(self):
        self.assertEqual(sa.rewrite_harness_paths("foo/bin/ctx"),
                         "foo/bin/ctx")

    def test_rewrites_multiple(self):
        result = sa.rewrite_harness_paths("bin/ctx and gates/verdict.py")
        self.assertIn("$HARNESS_ROOT/bin/ctx", result)
        self.assertIn("$HARNESS_ROOT/gates/verdict.py", result)


class TestHarnessDirPrefixes(unittest.TestCase):
    def test_expected_prefixes(self):
        self.assertEqual(sa.HARNESS_DIR_PREFIXES,
                         ("bin", "gates", "tools", "rules", "schemas"))

    def test_no_bare_gate(self):
        self.assertNotIn("gate", sa.HARNESS_DIR_PREFIXES)


if __name__ == "__main__":
    unittest.main()
