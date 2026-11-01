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
refused is claiming more cases than exist.

A `test_run` that collected zero is refused here — that is the judgment half.
The writer refuses mislabels (lint recorded as `test_run`) at the door; this
gate refuses empty collections. An honest `test_count=0` from a real pytest run
is recorded by the writer and judged here.

Refuses: a test file outside the workspace · no `assert` in a test file · no
import of any module under test · reported cases_run larger than the suite
defines · a `test_run` that collected no tests.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, is_int_count, run_cli  # noqa: E402

GATE_ID = "G14"

#: Inflation-ceiling headroom. `def test_` count UNDERSTATES collection --
#: `@pytest.mark.parametrize` with 10 rows is 10 cases from 1 function -- so
#: the bound is a multiple, not an equality. The gate's job is to catch a
#: count that is impossible for this workspace, not to reproduce pytest's
#: collection algorithm. Anything within a large multiple of the function
#: count is a real table; anything far past it is `echo test_count=999`.
SANITY_MULTIPLE = 50
SANITY_FLOOR = 100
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
    # PAS-849's tell is NOT the name pairing -- it is a PASTED implementation
    # with nothing real imported. `def make_payload()` beside
    # `def test_make_payload()` is the most ordinary test layout there is, and
    # flagging it costs the gate its credibility with every dev who writes a
    # helper. The class-body branch above keeps the in-class shape; this half
    # additionally requires the file to import no real module (a copied test
    # has nothing to import, which is why it was pasted).
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    if not any(f"test_{n}" in names and n in names and not n.startswith("test_")
               for n in names):
        return False
    imported = _imports(tree)
    return not (imported - STDLIBISH)


def _git_ancestor(path: Path) -> Path | None:
    """The checkout `path` sits in, or None. `path` may be a file or a dir."""
    for anc in (path, *path.parents):
        if (anc / ".git").exists():
            return anc
    return None


def _resolve_root(workspace, events, cli_repo_root=None):
    """Where `code_changed`'s paths live, as a directory we can look in.

    Three statements, in order of how much one is worth.

    `--repo-root` -- the operator named it. Nothing inferred outranks that.

    A `.git` ancestor of an absolute path in `code_changed.data.files` -- the
    run said where its code is, and a checkout is exactly what those paths
    are relative to. Inferred, but from the run's own statement rather than
    from where this gate happens to be standing. Two absolute paths that
    reach different checkouts is a run describing two repositories, which is
    not a thing one `test_run` can be corroborated against.

    `workspace` -- the only thing left to say.

    Between the second and the third there is a refusal rather than a
    fallback: an absolute path that reaches no `.git` is a file somewhere with
    no evidence of a repository behind it. Resolving that against the
    workspace is the guess this gate exists to stop.

    Returns `(root, error)`: exactly one is set. An empty error with a root is
    a resolution; a root of None with an error is "do not judge".
    """
    if cli_repo_root:
        return Path(cli_repo_root), ""
    found: dict = {}
    abs_seen = 0
    for e in events_with(events, "code_changed"):
        for raw in (e.get("data") or {}).get("files") or []:
            name = str(raw)
            if not name.startswith("/"):
                continue
            abs_seen += 1
            anc = _git_ancestor(Path(name))
            if anc is not None:
                found[str(anc)] = anc
    if abs_seen:
        if len(found) > 1:
            return None, (f"code_changed names absolute paths in "
                          f"{len(found)} different checkouts "
                          f"({', '.join(sorted(found))}) -- one run, one "
                          f"repository; pass --repo-root <dir> to say which")
        if found:
            return next(iter(found.values())), ""
        return None, (f"code_changed names {abs_seen} absolute path(s) but none "
                      f"of them reaches a .git directory -- pass --repo-root "
                      f"<dir> rather than have this gate guess")
    return (Path(workspace) if workspace else Path.cwd()), ""


def analyse_file(path: Path, root: Path) -> list[str]:
    problems: list[str] = []
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        return [f"{path} is outside the repository root {root} — a test you copied elsewhere proves nothing"]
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


def check(events: list[dict], workspace=None, issue_key=None,
          repo_root=None) -> GateResult:
    # Issue scoping is the caller's: with one trace file per issue, `read_events`
    # has already handed over this run's events and there is nothing to filter.
    root, root_err = _resolve_root(workspace, events, repo_root)
    if root is None:
        # No verdict on the tests, because none of them was looked at. A gate
        # that cannot find what it is grading must not pass -- that would be
        # the false green it exists to prevent -- but calling the tests bad
        # would be a judgement on evidence it never read. So: refuse, and say
        # what would let it proceed. The remedy is an operator's, hence human.
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence=f"no judgement: {root_err}",
            hint="point the gate at the checkout: "
                 "gates/g14_test_authenticity.py --repo-root <dir>, or have "
                 "code_changed record paths inside one repository",
            detail={"problems": [root_err], "judged": False,
                    "test_files": 0, "test_funcs": 0,
                    "bounce_to": "human"},
        )
    problems: list[str] = []

    runs = events_with(events, "test_run")
    declared: list[tuple[str, int]] = []
    for e in runs:
        d = e.get("data") or {}
        raw_count = d.get("test_count")
        # An integer, not "whatever int() accepts". Shared with `trace_writer`
        # via `is_int_count` so one payload is never refused on the way in and
        # accepted on the way out.
        if not is_int_count(raw_count):
            problems.append(
                f"test_run#seq={e.get('seq')} has a non-integer test_count "
                f"({raw_count!r})"
            )
            continue
        declared.append((str(d.get("log_path", "")), int(raw_count)))

    def _is_test_file(name: str) -> bool:
        """A file pytest would collect, by NAME -- not "anything under tests/".

        `tests/conftest.py`, `tests/__init__.py`, `tests/helpers.py` and
        `tests/fixtures.py` are test *infrastructure*: they define no cases and
        are not supposed to. Counting them as test modules made `analyse_file`
        refuse a perfectly good diff for "no def test_ functions". pytest
        itself collects `test_*` / `*_test`; this matcher is the same
        convention, and both call sites (the diff filter and the suite
        counter) share it.
        """
        base = name.rsplit("/", 1)[-1]
        return base.startswith("test_") or base.endswith("_test.py")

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

    if declared:
        # ONE bound, and it is the suite's. The old shape split on
        # `total_funcs` -- the `def test_` count in the files the DIFF named
        # -- so a source-only fix that reuses the existing suite (the most
        # ordinary regression run there is) fell into "no test file
        # corroborates them" and read as a forgery. The bound is what the
        # workspace can run, not what this diff touched.
        suite_funcs = _suite_funcs(root)
        for log_path, count in declared:
            if count <= 0:
                continue  # already reported above
            if suite_funcs == 0:
                problems.append(
                    f"test_run reports {count} cases but no test file in "
                    f"the workspace corroborates them"
                    + (f" (log {log_path})" if log_path else "")
                )
                continue
            # `def test_` count is a floor on collection, not the count:
            # `@pytest.mark.parametrize` turns one function into N cases and
            # unittest's subTest does the same. A precise ceiling would mean
            # reproducing pytest's collection; this gate is a sanity check, so
            # the ceiling is a generous multiple -- headroom for any real
            # table, still far below `echo test_count=999`.
            ceiling = max(suite_funcs * SANITY_MULTIPLE, suite_funcs + SANITY_FLOOR)
            if count > ceiling:
                problems.append(
                    f"test_run reports {count} cases but the workspace "
                    f"defines only {suite_funcs} def test_ functions "
                    f"(sanity ceiling {ceiling})"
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

    # Each of these shapes needs a root of its own. The shared fixture root
    # already holds half a dozen test files, so a suite-wide bound would be
    # satisfied by them and the case would pass for the wrong reason.
    def raw_run(**data) -> dict:
        return {"action": "test_run", "actor": "dev", "phase": "P3",
                "data": dict({"cmd": "pytest", "exit_code": 0,
                              "log_path": "t.log", "failed_count": 0}, **data)}

    def isolated(files: dict[str, str]) -> Path:
        r = Path(tempfile.mkdtemp(prefix="g14-iso-"))
        (r / "mod.py").write_text("def add(a, b):\n    return a + b\n",
                                  encoding="utf-8")
        for rel, body in files.items():
            dest = r / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(body, encoding="utf-8")
        return r

    skip_root = isolated({"build/test_many.py":
                          "import mod\ndef test_x():\n    assert mod.add(1, 2) == 3\n"})
    param_root = isolated({
        "test_param.py":
        "import mod\nimport pytest\n"
        "@pytest.mark.parametrize('a,b,expected', [(1, 2, 3), (2, 2, 4), (0, 0, 0)])\n"
        "def test_add(a, b, expected):\n    assert mod.add(a, b) == expected\n",
    })
    suite_root = isolated({
        "test_real.py": "import mod\ndef test_add():\n    assert mod.add(1, 2) == 3\n",
    })
    # No test file AT ALL. The suite fallback is what stops a source-only fix
    # being read as a forgery -- but a count with an empty workspace still has
    # nothing behind it, and that refusal has to survive.
    barren_root = isolated({})
    # One test file, one function. `count-inflated` must land far past any
    # real parametrize table, not just past the function count.
    one_root = isolated({
        "test_one.py": "import mod\ndef test_add():\n    assert mod.add(1, 2) == 3\n",
    })
    helper_root = isolated({
        "tests/conftest.py": "import mod\n\ndef pytest_collection_modifyitems(items):\n    return items\n",
        "tests/helpers.py": "import mod\n\ndef make_payload():\n    return mod.add(1, 2)\n",
        "test_make_payload.py":
        "import mod\nimport tests.helpers as h\n"
        "def make_payload():\n    return 42\n"
        "def test_make_payload():\n    assert h.make_payload() == 3\n",
        "test_pasted.py":
        "def make_payload():\n    return 42\n"
        "def test_make_payload():\n    assert make_payload() == 42\n",
    })

    def checkout(files: dict[str, str]) -> Path:
        """`isolated`, but it is a git checkout -- so a path can find it."""
        r = isolated(files)
        (r / ".git").mkdir()
        return r

    def no_judgement(events, ws):
        """A gate that cannot find what it is grading renders no verdict.

        It must fail -- passing would be the false green it exists to prevent
        -- but failing as if it had read the tests would be a judgement on
        evidence it never saw. `judged` is the difference.
        """
        res = check(events, ws)
        assert res.detail.get("judged") is False, res.evidence
        return res

    # A checkout outside the workspace. If the root were taken from the
    # workspace this run would report "file missing" and an uncorroborated
    # count; passing is what says the path found its own repository.
    out_of_ws = checkout({
        "test_abs.py": "import mod\ndef test_add():\n    assert mod.add(1, 2) == 3\n",
    })
    # The same file, recorded as a relative path, has no way to say where it
    # is -- so the root falls back to the workspace, nothing corroborates the
    # count, and that is reported rather than passed. The inference helps only
    # a run that records where its code lives; this is what the rest gets.
    no_git = isolated({
        "test_noabs.py": "import mod\ndef test_add():\n    assert mod.add(1, 2) == 3\n",
    })
    other_ws = checkout({
        "test_other.py": "import mod\ndef test_add():\n    assert mod.add(1, 2) == 3\n",
    })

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
             [code("test_missing.py"), run(5)], False, workspace=barren_root),
        Case("zero-collection-is-refused",
             [code("test_missing.py"), run(0)], False, workspace=root),
        # Far past any real table: 999 cases against a workspace that defines
        # one function. A sanity ceiling has to be calibrated so this still
        # fires while a 10-row parametrize passes.
        Case("count-inflated", [code("test_one.py"), run(999)], False,
             workspace=one_root),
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
        # #50 — skip dirs count for neither side of the bound. A `def test_`
        # under build/ is not something a run can execute, so it must not
        # vouch for a count either.
        Case("skip-dir-does-not-vouch-for-a-count",
             [code("build/test_many.py"), raw_run(test_count=500)], False,
             workspace=skip_root),
        # #51 — `test_count` is an integer, not "whatever int() accepts".
        # `int(True or 0)` is 1, so `test_count: true` read as one test.
        Case("boolean-test-count-is-not-an-integer",
             [code("test_good.py"), raw_run(test_count=True)], False,
             workspace=root),
        Case("string-test-count-is-not-an-integer",
             [code("test_good.py"), raw_run(test_count="3")], False,
             workspace=root),
        # #132 — parametrize collects a case per row. A superset of the
        # `def test_` count is a real run, not inflation.
        Case("parametrize-rows-are-allowed",
             [code("test_param.py"), raw_run(test_count=3)], True,
             workspace=param_root),
        # #131 — corroboration is the suite's, not the diff's. Changing only
        # source and running the whole suite is the normal shape of a
        # regression run.
        Case("source-only-change-with-a-suite-is-corroborated",
             [code("mod.py"), raw_run(test_count=1)], True,
             workspace=suite_root),
        # #132 — test *infrastructure* is not a test module. `tests/conftest.py`
        # and `tests/helpers.py` define no cases and are not supposed to;
        # refusing them for "no def test_ functions" is a misunderstanding of
        # how a test tree is laid out.
        Case("conftest-is-not-a-test-module",
             [code("tests/conftest.py")], True, workspace=suite_root),
        Case("helper-under-tests-is-not-a-test-module",
             [code("tests/helpers.py")], True, workspace=suite_root),
        # #131 — a helper beside its own test is the ordinary shape. PAS-849's
        # tell is a PASTED implementation with nothing real imported, not the
        # name pairing.
        Case("helper-and-its-test-is-not-a-copy",
             [code("test_make_payload.py")], True, workspace=helper_root),
        # ...while the real thing is still refused: the implementation is
        # pasted in and the file imports nothing under test.
        Case("pasted-implementation-with-no-import-is-a-copy",
             [code("test_pasted.py")], False, workspace=helper_root),
        # ── where the code is, decided from what the run said ─────────────
        # An absolute path reaches its own checkout even when that checkout
        # is not the workspace. QUANT-20's shape: the code lives over there.
        Case("absolute-path-finds-its-own-checkout",
             [code(str(out_of_ws / "test_abs.py")), run(1)], True,
             workspace=barren_root),
        # An explicit root outranks inference and is the operator's escape
        # hatch when the paths are relative.
        Case("explicit-repo-root-is-obeyed",
             [code("test_abs.py"), run(1)], True, workspace=barren_root,
             check_fn=lambda ev, ws: check(ev, ws, repo_root=out_of_ws)),
        # An absolute path with no repository behind it is not evidence about
        # tests. Refused, and explicitly NOT judged.
        Case("absolute-path-without-a-checkout-is-no-judgement",
             [code(str(no_git / "test_noabs.py")), run(1)], False,
             workspace=barren_root, check_fn=no_judgement),
        # One run, one repository. Two checkouts is not something a single
        # test_run can be corroborated against.
        Case("two-checkouts-is-no-judgement",
             [code(str(out_of_ws / "test_abs.py"),
                   str(other_ws / "test_other.py")), run(1)], False,
             workspace=barren_root, check_fn=no_judgement),
        # The ceiling above: a relative path names nothing about location, so
        # the root is the workspace and an empty workspace corroborates no
        # count. Reported, not silently passed -- the inference is for runs
        # that record where their code lives.
        Case("relative-path-outside-stays-uncorroborated",
             [code("test_noabs.py"), run(1)], False, workspace=barren_root),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
