#!/usr/bin/env python3
"""G30 — a claim about the tree has to name something in the tree.

A run narrates what it did: "the 107 tests pass", "`test_x` passes under
discover", "`window_keys` is now the window predicate". Those sentences are
evidence-shaped and they are read as evidence. Every other gate checked the
work; none checked the *report* of the work.

So: when narration names a test, a gate or a file, that thing has to exist.

Careful what that does and does not mean. Auditing QUANT-34, two names looked
fabricated and were not: `window_keys` (`gates/_lib.py`) and `test_uuid_as_
issue_key_opens_window` (`tests/test_issue_scoped_gates.py`) were both real,
added and narrated together -- then a later rewrite deleted the code and left
the narration. A claim is stale, not false, when the tree moved under it. This
gate cannot tell those apart and does not try to; it says only "this name is
not there now", which is the sentence a human needs either way.

Scope is deliberately narrow, because precision is the whole value of this
gate. A noisy gate gets loosened the first time it cries wolf, and then it is
worth less than nothing. Measured against the real trace before writing this:

  bare snake_case identifiers   127 tokens, 109 unresolvable  (86% false)
      `verifier_iteration`, `brief_ref`, `needs_changes`, `ac_judgements`,
      `complete_single_turn` -- contract vocabulary and metadata keys, not
      code symbols. Not checked.
  path tokens                   almost no noise, and it caught a real one
      (`.multica/task/pytest.log` narrated, absent on disk)
  test_* with >=2 underscores   clean once paths are stripped
  gate ids (gNN_*)              clean once paths are stripped

Three classes are checked, and nothing else:

  1. file paths      -- must exist on disk
  2. test names      -- must be discoverable (unittest discover) or defined
  3. gate names      -- must be a gate module (what `--self-test` lists)

Paths are blanked out *before* the symbol scan. `.multica/task/g11_repro_local.log` is
a log file; read as a bare token it is `g11_repro_local`, a gate that does not
exist. The path is the truth, so the path goes first.

Existence only. This gate does not re-run anything: a test that exists but
passes for the wrong reason is a finding for CI's real run, not for a scan of
prose (see the risk list). What it refuses is a name with nothing behind it.

Reads the trace and nothing else. Commit messages and `.multica/task/*.json` carry the
same kind of narration and are just as writable -- a gate that trusts the
thing it is auditing is not a gate. Those surfaces are a one-time manual audit
of the run, not a standing check.
"""

from __future__ import annotations

import ast
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, run_cli  # noqa: E402

GATE_ID = "G30"
GATE_NAME = "claims_verifiable"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review", "finalize")
GATE_STOPS = "narrating a test, a gate or a file that is not in the tree"
# Review is where an unverifiable claim should have been caught. QUANT-34's
# two fabrications survived an independent review that read the prose and did
# not check it.
BOUNCE_TARGET = "review"

# A path is a run of slash-separated segments ending in a dotted filename.
# Absolute paths are allowed: a run reports where it actually was.
PATH_RE = re.compile(
    r"(?<![\w:/.\-])(?:/[\w.\-]+)+/\w[\w.\-]*\.\w{1,5}\b"
    r"|(?<![\w/.\-])(?:[\w.\-]+/)+[\w.\-]+\.\w{1,5}\b"
)
TEST_RE = re.compile(r"\btest_[a-z0-9_]+\b")
GATE_RE = re.compile(r"\bg\d{2}_[a-z0-9_]+\b")

# `test_key`, `test_value`, `test_verdict` are field names in prose. A real
# test in this repo has at least two (`test_bounce_targets_closed_set`,
# `test_authority_events_stay_in_shared`). One underscore is not a claim.
MIN_TEST_UNDERSCORES = 2


def narrative_texts(events: list[dict]) -> list[str]:
    """Every free-text value on the trace, one string per field."""
    out: list[str] = []
    for e in events or []:
        for v in (e.get("data") or {}).values():
            if isinstance(v, str) and v.strip():
                out.append(v)
    return out


def claim_tokens(text: str) -> tuple[list[str], list[str], list[str]]:
    """(paths, test names, gate names) named by one string.

    Paths are removed before the symbol scan -- see the module docstring.
    """
    paths = PATH_RE.findall(text)
    stripped = PATH_RE.sub(" ", text)
    tests = [t for t in TEST_RE.findall(stripped)
             if t.count("_") >= MIN_TEST_UNDERSCORES]
    gates = GATE_RE.findall(stripped)
    return paths, tests, gates


def discoverable_tests(root: Path | None = None) -> set[str]:
    """Tests in ``<root>/tests`` via unittest discovery and AST scan.

    Using ``ast`` alongside ``unittest`` covers pytest repositories (nested
    under ``tests/unit/``, ``async def test_*``, or importing packages absent
    under ``python3 -I``) without executing test modules.
    """
    names: set[str] = set()
    base = Path(root) if root else Path.cwd()
    tests_dir = base / "tests"
    if not tests_dir.is_dir():
        return names
    try:
        loader = unittest.TestLoader()
        seen: set[int] = set()

        def walk(suite):
            for t in suite:
                if isinstance(t, unittest.TestSuite):
                    walk(t)
                elif id(t) not in seen:
                    seen.add(id(t))
                    names.add(t.id().split(".")[-1])

        walk(loader.discover(str(tests_dir), top_level_dir=str(base)))
    except Exception:  # noqa: BLE001 - discovery is a hint, not the whole answer
        pass
    # Module stems and AST-parsed test functions cover nested pytest suites.
    for p in tests_dir.rglob("*.py"):
        names.add(p.stem)
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name.startswith("test_")):
                names.add(node.name)
    return names


def gate_modules(root: Path | None = None) -> set[str]:
    """The stems `gates/g*.py` -- what each gate's `--self-test` lists."""
    gdir = (Path(root) if root else Path.cwd()) / "gates"
    if not gdir.is_dir():
        gdir = Path(__file__).resolve().parent
    if not gdir.is_dir():
        return set()
    return {p.stem for p in gdir.glob("g*.py") if p.stem[1:2].isdigit()}


def check(events: list[dict], workspace=None, issue_key=None,
          repo_root=None) -> GateResult:
    del issue_key  # a claim is checked against the tree, not against one issue
    root = Path(repo_root) if repo_root else (
        Path(workspace) if workspace else Path.cwd()
    )
    tests = discoverable_tests(root)
    mods = gate_modules(root)

    problems: list[str] = []
    checked = 0

    for text in narrative_texts(events):
        paths, test_names, gate_names = claim_tokens(text)

        for rel in paths:
            checked += 1
            p = Path(rel)
            if not p.is_absolute():
                p = root / rel
            if not p.exists():
                problems.append(f"narrated file {rel!r} is not in the tree")

        for name in test_names:
            # An assembled workspace ships `gates/` but not `tests/`. With no
            # universe to check against, a name cannot be called fake -- so the
            # class is skipped rather than failing everything it cannot see.
            if not tests:
                continue
            checked += 1
            if name not in tests:
                problems.append(f"narrated test {name!r} is not discoverable")

        for name in gate_names:
            if not mods:
                continue
            checked += 1
            if name not in mods:
                problems.append(f"narrated gate {name!r} is not a gate module")

    if problems:
        # De-duplicated and capped: one fabricated name repeated across twenty
        # events is one finding, not twenty.
        uniq = list(dict.fromkeys(problems))
        shown = uniq[:10]
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence=f"{len(uniq)} unverifiable claim(s): " + "; ".join(shown),
            hint="a claim has to name something in the tree. Correct the "
                 "narration, or add the thing it names — do not drop the "
                 "sentence and keep the conclusion",
            detail={"problems": uniq, "checked": checked},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{checked} narrated name(s), all resolve in the tree",
        detail={"checked": checked},
    )


def _path_stem_is_not_a_gate(events, ws):
    """`g11_repro_local` is a filename, not a gate id."""
    paths, _tests, gates = claim_tokens("log at .multica/task/g11_repro_local.log")
    ok = bool(paths) and not gates
    return GateResult(gate=GATE_ID, passed=ok,
                      evidence=f"paths={paths} gate-tokens={gates}")


def _nested_pytest_workspace(events, ws):
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        sub = Path(td) / "tests" / "unit"
        sub.mkdir(parents=True)
        (sub / "test_alpha.py").write_text(
            "import nonexistent_pytest_dep\n"
            "async def test_alpha_signal_runs():\n    assert True\n",
            encoding="utf-8",
        )
        return check(events, workspace=td)


def self_test() -> list[Case]:
    def note(text: str, action: str = "test_run") -> dict:
        return {"action": action, "actor": "dev", "phase": "P2",
                "data": {"cmd": "x", "log_path": text}}

    def wb(text: str) -> dict:
        return {"action": "writeback", "actor": "dev", "phase": "P7",
                "data": {"field": "note", "value": text,
                         "target": "issue", "issue_id": "QUANT-99"}}

    return [
        Case("clean", [note("ran the suite")], True),
        # The shape of a fabricated claim. (Not a real name: `test_uuid_as_
        # issue_key_opens_window` is a genuine test in tests/test_issue_scoped_
        # gates.py -- a fixture that names a real thing would prove nothing.)
        Case("phantom-test",
             [wb("test_this_name_is_in_no_file_anywhere_xyz passes under discover")],
             False),
        Case("phantom-gate", [wb("g99_not_a_gate now blocks it")], False),
        Case("phantom-file", [wb("see .multica/task/report_that_never_happened.log")], False),
        # Names that are vocabulary, not claims. These five are the ones that
        # measured as noise on the real trace; they must not fail the gate.
        Case("contract-vocabulary-is-not-a-claim",
             [wb("verifier_iteration 1, brief_ref deliverables, needs_changes; "
                 "ac_judgements rolled up, complete_single_turn")], True),
        # `test_key` is a field name, not a test name.
        Case("one-underscore-test-is-a-field-name",
             [wb("data.test_key and data.test_value are the fields")], True),
        # A path is the truth even when its stem looks like a symbol. The
        # assertion is about classification, not about the file existing --
        # `.multica/task/` is runtime output and is not in the repository, so a fixture
        # that leaned on one passed on the machine that happened to have a
        # scratch directory and failed on CI's clean checkout.
        Case("path-stem-is-not-a-gate",
             [wb("log at .multica/task/g11_repro_local.log")], True,
             check_fn=_path_stem_is_not_a_gate),
        # Real names resolve.
        Case("real-names",
             [wb("tests/test_gate_lib.py and gates/g05_loop_breaker run")], True),
        # A test name that genuinely exists must not be flagged. This is the
        # case that caught a wrong fixture in this very file: it reported a
        # real test as fabricated because the tree had moved under the claim.
        Case("real-test-name", [wb("test_bounce_targets_closed_set passes")], True),
        # Nested pytest / async tests in a product workspace resolve via AST
        # without requiring unittest importability from CWD.
        Case("nested-pytest-workspace",
             [wb("test_alpha_signal_runs passes")], True,
             check_fn=_nested_pytest_workspace),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
