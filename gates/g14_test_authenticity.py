#!/usr/bin/env python3
"""G14 — a test that cannot fail is not a test.

Two ways this went wrong before. PAS-849: a sandbox lacked the dependency, so
the agent copied the class under test next to its own test and tested the copy
— the test passed and the real bug stayed. Then someone simply wrote
`echo '{"status":"PASS","cases_run":5}'`.

So the tests are parsed, not read. Python's `ast` module answers the questions
that matter: does the file exist inside the workspace, does it actually assert
anything, does it import the thing it claims to test, and does the reported
case count claim more than the files define?

The count is checked one way only, against the suite the workspace could run —
not against the files this diff touched. A run of one file among many is a real
run, and so is `pytest tests/unit/` when the diff touched one file; a two-sided
window called both of those drift and cost the gate its credibility. What is
refused is claiming more cases than exist. A `test_run` that collected zero is
refused too: that is not a test run, and lint belongs in `code_compiled`.

Refuses: a test file outside the workspace · no `assert` in a test file · no
import of any module under test · reported cases_run larger than the suite
defines · a `test_run` that collected no tests.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, run_cli  # noqa: E402

GATE_ID = "G14"
GATE_NAME = "unit_test_authenticity"
GATE_OWNERS = ("dev", "dev-debug", "test")
GATE_STOPS = "tests that cannot fail: no assert, no import of the code under test, or inflated case counts"
BOUNCE_TARGET = "test"

# Modules a test may import without touching anything real.
STDLIBISH = {
    "os", "sys", "json", "re", "math", "time", "pathlib", "typing", "collections",
    "itertools", "functools", "unittest", "pytest", "numpy", "pandas", "tempfile",
    "logging", "datetime", "decimal", "random", "copy", "textwrap", "subprocess",
    "shutil", "enum", "dataclasses", "contextlib", "abc", "hashlib", "io", "ast",
}

# `TOLERANCE` used to allow a two-sided drift between cases_run and the
# def test_ count. It is gone: the baseline is the union of test files the
# trace touched, not the set this run executed, so any two-sided window
# mislabels a legitimate subset run. Inflation is the only thing worth
# refusing.


def _imports(tree: ast.AST) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.add((a.name or "").split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                out.add(node.module.split(".")[0])
            # `from . import mod` has level=1 and module=None; the names are
            # the import. The old branch required both and so recorded
            # nothing -- a relative import of the very module under test
            # looked like "no real import at all".
            elif node.level:
                for a in node.names:
                    if a.name and a.name != "*":
                        out.add(a.name.split(".")[0])
    return out


def _has_assert(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            # `assert True` asserts nothing. A suite of those met the "has an
            # assertion" half of the check while testing zero behaviour.
            probe = node.test
            if isinstance(probe, ast.Constant) and probe.value in (True, False, None, 1, 0, ""):
                continue
            return True
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "attr", None) or getattr(fn, "id", None)
            if isinstance(name, str) and (name.startswith("assert") or name == "raises"):
                return True
    return False


def _test_funcs(tree: ast.AST) -> int:
    return sum(1 for node in ast.walk(tree)
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name.startswith("test_"))


def _copy_pair(tree: ast.AST, path: Path) -> bool:
    """A `def x` immediately followed by `def test_x` often means the agent
    pasted the implementation into the test file to dodge a missing import."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for child in node.body:
            if isinstance(child, ast.FunctionDef) and child.name.startswith("test_"):
                base = child.name[len("test_"):]
                if any(isinstance(c, ast.FunctionDef) and c.name == base
                       for c in node.body):
                    return True
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    return any(f"test_{n}" in names and n in names and n.startswith("test_") is False
               for n in names)


def analyse_file(path: Path, root: Path) -> list[str]:
    problems: list[str] = []
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        return [f"{path} is outside the workspace — a test you copied elsewhere proves nothing"]
    del rel

    if not path.is_file():
        # Not a verdict. `code_changed` records what changed then; by the time
        # this gate runs the file may have been renamed, moved or deleted —
        # `tests/unit/test_factor_combiner.py` was reported missing at 11:34
        # and existed at 12:14. There is nothing here to analyse, so there is
        # nothing to refuse. The forgery this once reached for (a claimed test
        # that was never written) is caught by the corroboration check:
        # cases reported with no test file in the diff at all.
        return []

    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        return [f"{path} does not parse: {exc}"]

    if _test_funcs(tree) == 0:
        problems.append(f"{path.name}: no def test_ functions")
    if not _has_assert(tree):
        problems.append(f"{path.name}: no assert and no assertion helper — "
                        f"a test that cannot fail is not a test")

    imported = _imports(tree)
    real = imported - STDLIBISH
    if not real:
        problems.append(
            f"{path.name}: imports nothing under test "
            f"(only {sorted(imported)[:6]}) — this tests nothing real"
        )

    if _copy_pair(tree, path):
        problems.append(f"{path.name}: defines an implementation beside its own test — "
                        f"that is the PAS-849 copy-test pattern")

    return problems


def check(events: list[dict], workspace=None) -> GateResult:
    root = Path(workspace) if workspace else Path.cwd()
    problems: list[str] = []

    runs = events_with(events, "test_run")
    declared: list[tuple[str, int]] = []
    for e in runs:
        d = e.get("data") or {}
        try:
            declared.append((str(d.get("log_path", "")), int(d.get("test_count") or 0)))
        except (TypeError, ValueError):
            problems.append(f"test_run#seq={e.get('seq')} has a non-integer test_count")

    def _is_test_file(name: str) -> bool:
        return (name.startswith("test_") or "/test" in name
                or name.endswith("_test.py") or "tests/" in name)

    def _suite_funcs(base: Path) -> int:
        """Every `def test_` the workspace could run, not just this diff's.

        The inflation bound has to be what a run is *able* to execute.
        `pytest tests/unit/` runs the whole suite while `code_changed` names
        one file; bounding on the touched set calls that inflation and puts a
        false positive back exactly where the two-sided window used to live.
        """
        skip = {".git", ".venv", "venv", "node_modules", "__pycache__",
                ".tox", ".mypy_cache", ".pytest_cache", "dist", "build"}
        total = 0
        if not base.is_dir():
            return 0
        for p in base.rglob("*.py"):
            try:
                rel = p.relative_to(base).as_posix()
            except ValueError:
                continue
            # Prune on the path relative to the workspace. `p.parts` carries
            # the ancestors of `base` too, so a checkout under /.../build/...
            # would skip every file and silently turn the inflation check off.
            if any(part in skip for part in rel.split("/")):
                continue
            # Same matcher `check()` uses on the diff's names, applied to the
            # same shape of path — two conventions is how a `pkg/test/x.py`
            # gets counted by one and missed by the other.
            if not _is_test_file(rel):
                continue
            try:
                total += _test_funcs(ast.parse(p.read_text(encoding="utf-8")))
            except (SyntaxError, OSError, ValueError):
                # ValueError: UnicodeDecodeError and ast.parse on embedded
                # NULs. One non-UTF-8 file in the tree must not raise out of
                # a gate that is supposed to report on the rest.
                pass
        return total

    checked = 0
    total_funcs = 0
    for e in events_with(events, "code_changed"):
        for rel in (e.get("data") or {}).get("files") or []:
            name = str(rel)
            if not _is_test_file(name):
                continue
            checked += 1
            p = root / name
            problems.extend(analyse_file(p, root))
            if p.is_file():
                try:
                    total_funcs += _test_funcs(ast.parse(p.read_text(encoding="utf-8")))
                except (SyntaxError, OSError):
                    pass

    # Zero-collection is refused whatever the diff named. Hoisted above the
    # branch chain so it holds even when every named test file is missing —
    # otherwise it sits inside a branch that has no reason to run.
    for log_path, count in declared:
        if count <= 0:
            problems.append(
                f"test_run reports test_count={count} — a run that "
                f"collected no tests is not a test run. Record lint and "
                f"static checks as code_compiled, not test_run"
            )

    if declared and total_funcs == 0:
        # No test file that exists backs the count: the diff named none, or
        # every file it named is gone. Either way a count with nothing behind
        # it is a claim, not evidence — and dropping the missing-file refusal
        # must not hand back the forgery it was reaching for.
        for log_path, count in declared:
            if count > 0:
                problems.append(
                    f"test_run reports {count} cases but no existing test "
                    f"file corroborates them"
                    + (f" (log {log_path})" if log_path else "")
                )
    elif declared and total_funcs:
        # The bound is the suite, not the diff. A run may execute a subset of
        # what the trace touched (one file of 24 cases) and it may execute a
        # superset (all of tests/unit/ while the diff touched one file).
        # Neither is inflation. Inflation is claiming more cases than the
        # workspace can run at all.
        suite_funcs = _suite_funcs(root)
        for log_path, count in declared:
            if count <= 0:
                continue  # already reported above
            if suite_funcs and count > suite_funcs:
                problems.append(
                    f"test_run reports {count} cases but the workspace "
                    f"defines only {suite_funcs} def test_ functions"
                )

    if problems:
        # Same mistake repeated once per event is noise, not evidence. Keep
        # first occurrence and say how many times it fired.
        uniq: list[str] = []
        for p in problems:
            if p not in uniq:
                uniq.append(p)
        shown = [p if problems.count(p) == 1 else f"{p} (x{problems.count(p)})"
                 for p in uniq]
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(shown),
            hint="write tests that import the real module and assert something. "
                 "A count is honest when it is what those tests collect — and a "
                 "lint or static check is not a test run: record it as "
                 "code_compiled",
            detail={"problems": problems, "test_files": checked,
                    "test_funcs": total_funcs},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence=f"{checked} test file(s), {total_funcs} test function(s), "
                               f"counts consistent")


def self_test() -> list[Case]:
    import tempfile

    root = Path(tempfile.mkdtemp(prefix="g14-"))
    (root / "mod.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    good = root / "test_good.py"
    good.write_text(
        "import mod\n\ndef test_add():\n    assert mod.add(1, 2) == 3\n",
        encoding="utf-8")
    noassert = root / "test_noassert.py"
    noassert.write_text(
        "import mod\n\ndef test_add():\n    print(mod.add(1, 2))\n",
        encoding="utf-8")
    noint = root / "test_noint.py"
    noint.write_text("import json\n\ndef test_x():\n    assert True\n", encoding="utf-8")
    copied = root / "test_copied.py"
    copied.write_text(
        "def add(a, b):\n    return a + b\n\n"
        "def test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8")
    missing = root / "test_missing.py"

    def code(*files: str) -> dict:
        return {"action": "code_changed", "actor": "dev", "phase": "P2",
                "data": {"files": list(files),
                         "diff_stat": {"additions": 1, "deletions": 0}}}

    def run(count: int) -> dict:
        return {"action": "test_run", "actor": "dev", "phase": "P3",
                "data": {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
                         "test_count": count, "failed_count": 0}}

    big = root / "test_big.py"
    big.write_text(
        "import mod\n\ndef test_a():\n    assert mod.add(1, 2) == 3\n"
        "def test_b():\n    assert mod.add(0, 0) == 0\n"
        "def test_c():\n    assert mod.add(-1, 1) == 0\n",
        encoding="utf-8")

    return [
        Case("real-test", [code("test_good.py"), run(1)], True, workspace=root),
        Case("no-assert", [code("test_noassert.py")], False, workspace=root),
        Case("imports-nothing-real", [code("test_noint.py")], False, workspace=root),
        Case("copy-test-pattern", [code("test_copied.py")], False, workspace=root),
        # A named test file that is not on disk is not a verdict on its own.
        # `code_changed` is a record of what changed then; the file may have
        # been renamed or deleted since (observed: test_factor_combiner.py,
        # reported missing at 11:34 and present at 12:14).
        Case("file-missing", [code("test_missing.py")], True, workspace=root),
        # But a count with nothing existing behind it is a claim, not evidence.
        # Dropping the missing-file refusal must not hand the old forgery back.
        Case("count-uncorroborated-by-a-missing-file",
             [code("test_missing.py"), run(5)], False, workspace=root),
        Case("zero-collection-is-refused",
             [code("test_missing.py"), run(0)], False, workspace=root),
        Case("count-inflated", [code("test_good.py"), run(99)], False, workspace=root),
        # A run may execute a subset of what the trace touched: one file of one
        # case while the touched files define four is a real run, not drift.
        # What cannot happen is claiming more cases than the files define.
        Case("partial-run-is-not-drift",
             [code("test_good.py", "test_big.py"), run(1)], True, workspace=root),
        # And it may execute a superset. `pytest tests/unit/` runs the whole
        # suite while code_changed names one file; the bound is what the
        # workspace can run, not what this diff touched.
        Case("full-suite-is-not-inflation",
             [code("test_good.py"), run(4)], True, workspace=root),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
