#!/usr/bin/env python3
"""harness_audit — the harness audited against its own descriptions.

`verify.sh` grades the work agents do. This grades the harness: does the
repository's prose describe the repository's code. A harness that misdescribes
itself is not a smaller problem than an agent that misdescribes its work -- it
is the same problem one level up, and nothing was checking it.

Six surfaces, each a statement this repository makes about itself that can be
checked mechanically. The rule for what belongs here: a dimension must name a
claim the repo writes down and compare it to something the repo executes. An
opinion about style is not a claim and does not belong.

    0  nothing found
    1  findings, one per line:  <dimension>  <where>  <what>
    2  the audit could not run -- a directory or module it needs is missing

A dimension that cannot run is exit 2, never exit 0. An audit that silently
shrinks its own scope is the false green this file exists to prevent.
"""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Directories the audit reads. `.multica/task/` is run output and `.git/` is history --
#: neither is a statement the repo makes, so neither is audited.
SKIP = (".git", ".multica", "task", "__pycache__", ".venv", "venv", "node_modules")

#: Markdown that addresses a reader of this repo. `docs/` is guidance,
#: `prompts/` and `agents/` are instructions a worker will follow, so a dead
#: pointer in any of them sends someone to a file that is not there.
DOC_GLOBS = ("README.md", "CLAUDE.md", "rules/*.md", "docs/**/*.md",
             "prompts/*.md", "agents/**/*.md", "templates/*.md",
             "harness/daemon/CLAUDE.md")

#: Prose directories that tell a worker which command to run.
AGENT_PROSE = ("prompts/*.md", "rules/*.md", "agents/*/instructions.md",
               "harness/daemon/CLAUDE.md")

#: Where executable definitions live. `tests/` is excluded: a test helper is
#: used by discovery, not by name, and flagging those is noise.
CODE_DIRS = ("gates", "tools", "bin", "scripts")

#: Names that are entry points in their own right -- found by a loader, a CLI
#: dispatcher or a test runner rather than by being written somewhere. A name
#: outside this list that appears nowhere in the repo has no caller at all.
PUBLIC = {
    "check", "self_test", "main", "run_cli", "run_cli_module", "build_parser",
    "emit_event", "read_trace", "trace_path", "build", "ev", "load_writer",
    "GATE_ID", "GATE_NAME", "GATE_OWNERS", "GATE_STOPS", "BOUNCE_TARGET",
    "ACTION_SCHEMA", "EVENT_FIELDS", "HUMAN_ONLY_ACTIONS", "MUST_HAVE",
    "GateResult", "Case", "TraceError", "ContractError",
}

#: Spelled-out numbers, so "all twenty-two" counts as a total the way "30" does.
WORD_NUM = ("one two three four five six seven eight nine ten eleven twelve "
            "thirteen fourteen fifteen sixteen seventeen eighteen nineteen "
            "twenty twenty-one twenty-two twenty-three twenty-four "
            "twenty-five twenty-six twenty-seven twenty-eight twenty-nine "
            "thirty").split()
WORD_NUM_SET = set(WORD_NUM)

#: A phrase that asserts a TOTAL, as opposed to a subset. Only these are
#: checked -- "3 gates" in a sentence about one group is not a claim about the
#: whole, and reporting it would be the noise that makes an audit ignored.
#: `python3 gates/…` is why the count needs a word boundary.
#:
#: Each rule names the noun it counts, so the dimension knows which truth to
#: compare against. One rule per noun: a prose number is only checkable when
#: the sentence says what it is counting.
TOTAL_RULES = (
    ("gates", re.compile(
        r"(?:\b(?:the|all|every|共|总共)\b[\s，、]{0,2}(?:\w+[\s，、]{0,2}){0,2})?"
        r"\b(\d+|" + "|".join(WORD_NUM) + r")\s+(?:hard\s+)?gates\b"
        r"|(\d+)\s*道门"
        r"|\ball\s+([a-z]+-[a-z]+)\b",
        re.I,
    )),
    ("sections", re.compile(r"\b(\d+)\s*个?\s*sections?\b", re.I)),
)


def count_of(noun: str) -> int:
    """What the repo actually has, for the noun a sentence counted."""
    if noun == "gates":
        return len(gate_modules())
    if noun == "sections":
        v = ROOT / "scripts" / "verify.sh"
        if not v.is_file():
            raise AuditUnavailable("scripts/verify.sh is missing")
        return sum(1 for line in v.read_text(encoding="utf-8", errors="replace")
                   .splitlines() if line.startswith('echo "'))
    raise AuditUnavailable(f"no counter wired for {noun!r}")


class Finding:
    __slots__ = ("dim", "where", "what")

    def __init__(self, dim: str, where: str, what: str):
        self.dim, self.where, self.what = dim, where, what

    def __str__(self) -> str:
        return f"{self.dim}  {self.where}  {self.what}"


class AuditUnavailable(Exception):
    """The audit cannot run. Exit 2, never 0."""


# ── shared readers ───────────────────────────────────────────────────────────


def prose_files() -> list[Path]:
    out: list[Path] = []
    for pat in DOC_GLOBS:
        out.extend(sorted(ROOT.glob(pat)))
    return [p for p in out if p.is_file() and not _skipped(p)]


def agent_prose() -> list[Path]:
    out: list[Path] = []
    for pat in AGENT_PROSE:
        out.extend(sorted(ROOT.glob(pat)))
    return [p for p in out if p.is_file() and not _skipped(p)]


def _skipped(p: Path) -> bool:
    return any(f"/{s}/" in f"/{p.relative_to(ROOT).as_posix()}/" for s in SKIP)


def code_files() -> list[Path]:
    """Definitions the audit holds to account -- not its own.

    A tool that audits dead code and reports its own helpers as dead is a tool
    nobody runs twice. It is excluded from what it scans, and from the corpus
    below: its commentary discusses the names it is looking for, and a name
    vouched for by the audit's own prose would never be reported.
    """
    self = Path(__file__).resolve()
    out: list[Path] = []
    for d in CODE_DIRS:
        base = ROOT / d
        if not base.is_dir():
            raise AuditUnavailable(f"{d}/ is missing")
        out.extend(p for p in sorted(base.rglob("*.py"))
                   if not _skipped(p) and p.resolve() != self)
    return out


def gate_modules() -> list[Path]:
    gates = ROOT / "gates"
    if not gates.is_dir():
        raise AuditUnavailable("gates/ is missing")
    return sorted(p for p in gates.glob("g*.py") if not p.stem.startswith("g_"))


def lineno(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


# ── 1. the ladder lists every gate, and lists nothing that is not there ──────
#
# `rules/agent-quantities-principles.md` is the normative prose, and the
# ladder table in it is the list of gates. Two directions, two failure modes:
# a gate the table never listed (so nobody reading the spec knows it exists)
# and a path listed that was renamed away (so the spec describes a file that
# is gone). PAS-848's orphan gates were the first kind one level down -- a
# gate no prompt named. This is the same check on the document.
#
# The table, not any mention anywhere: a gate named once in passing is not
# listed. G23..G30 sat in prose below a table that stopped at G22, and a
# check over "mentioned somewhere" called that covered.

LADDER_ROW_RE = re.compile(
    r"^\|\s*G\d+\s*\|\s*`?(gates/g\d\d_[a-z0-9_]+\.py)`?", re.M)
ANY_GATE_PATH_RE = re.compile(r"`?(gates/g\d\d_[a-z0-9_]+\.py)`?")


def dim_spec_covers_gates() -> list[Finding]:
    spec_files = sorted(ROOT.glob("rules/*.md"))
    if not spec_files:
        raise AuditUnavailable("rules/ has no markdown to read")
    actual = {f"gates/{p.name}" for p in gate_modules()}
    listed: set[str] = set()
    named: dict[str, tuple[Path, int]] = {}
    for f in spec_files:
        text = f.read_text(encoding="utf-8", errors="replace")
        listed |= set(LADDER_ROW_RE.findall(text))
        for m in ANY_GATE_PATH_RE.finditer(text):
            named.setdefault(m.group(1), (f, lineno(text, m.start())))
    out = [Finding("spec-covers-gates", f"gates/{p.name}",
                   "the ladder in rules/ does not list this gate -- it is "
                   "enforced but not in the list, so nobody reading the spec "
                   "knows it exists")
           for p in gate_modules() if f"gates/{p.name}" not in listed]
    out += [Finding("spec-covers-gates", f"{f.relative_to(ROOT)}:{n}",
                    f"names {path!r}, which is not in gates/ -- the spec is "
                    f"documenting a file that does not exist")
            for path, (f, n) in sorted(named.items()) if path not in actual]
    return out


# ── 2. a count of gates in prose is the count of gates in code ───────────────
#
# The cheapest lie a document tells is a number, and it is the one nobody
# re-reads: "28 道门" survived two gate additions because no check compares
# the sentence to `len(gates/g*.py)`.


def dim_counts_are_correct() -> list[Finding]:
    out: list[Finding] = []
    want: dict[str, int] = {}
    for f in prose_files():
        text = f.read_text(encoding="utf-8", errors="replace")
        for noun, rule in TOTAL_RULES:
            for m in rule.finditer(text):
                # The rules differ in how many groups they carry, so take
                # whichever one filled in. `all fine-tuned` reaches here as
                # "fine-tuned" and dies at the digit test -- no special case.
                token = next((g for g in m.groups() if g), "").strip().lower()
                if not token:
                    continue
                said = (str(WORD_NUM.index(token) + 1)
                        if token in WORD_NUM_SET else token)
                if not said.isdigit():
                    continue
                want.setdefault(noun, count_of(noun))
                if int(said) == want[noun]:
                    continue
                out.append(Finding(
                    "counts-are-correct",
                    f"{f.relative_to(ROOT)}:{lineno(text, m.start())}",
                    f"claims {said} {noun}; the repo has {want[noun]}"))
    return out


# ── 3. a link points at something that exists ────────────────────────────────
#
# A relative link is a claim about the tree. Five of them in docs/decisions.md
# pointed one level too high and have been dead since the file moved -- nobody
# clicks every link in a review.


def dim_links_resolve() -> list[Finding]:
    out: list[Finding] = []
    for f in prose_files():
        text = f.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\]\((?![^)]*://|#)([^)]+)\)", text):
            target = m.group(1).split("#", 1)[0].strip()
            if not target:
                continue
            # `mention://agent/<uuid>` is a scheme, not a path. It renders as a
            # link and resolves as nothing on disk, and reporting it is how an
            # audit teaches people to stop reading it.
            if target.startswith("mailto:"):
                continue
            if not (f.parent / target).resolve().exists():
                out.append(Finding(
                    "links-resolve",
                    f"{f.relative_to(ROOT)}:{lineno(text, m.start())}",
                    f"links to {target!r}, which does not exist"))
    return out


# ── 4. what the verdict demands is what some contract promises ───────────────
#
# `verdict.MUST_HAVE` is the bar a run must clear. `contract.yaml` is the list
# of events a seat promises to produce. When the first demands an action no
# seat in the second ever promised, the requirement is a ghost: enforced with
# no owner and no instruction. `task_started` sat there for months -- it was in
# ACTION_SCHEMA and in every MUST_HAVE while no contract, brief or prompt ever
# asked for it. This is the check that would have caught it.


def dim_contracts_cover_verdict() -> list[Finding]:
    contracts = sorted(ROOT.glob("agents/*/contract.yaml"))
    if not contracts:
        raise AuditUnavailable("agents/ has no contract.yaml to read")
    try:
        sys.path.insert(0, str(ROOT))
        sys.path.insert(0, str(ROOT / "tools"))
        import trace_writer  # noqa: PLC0415
        from gates import verdict  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        raise AuditUnavailable(f"cannot import the schema or the verdict: {exc}")

    schema = set(trace_writer.ACTION_SCHEMA)
    demanded: set[str] = set()
    for need in verdict.MUST_HAVE.values():
        demanded |= set(need)

    produced: set[str] = set()
    out: list[Finding] = []
    for f in contracts:
        text = f.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(
                r"-\s*key:\s*(\S+)\s*\n\s*kind:\s*trace_event", text):
            action = m.group(1)
            produced.add(action)
            if action not in schema:
                out.append(Finding(
                    "contracts-cover-verdict",
                    f"{f.relative_to(ROOT)}:{lineno(text, m.start())}",
                    f"promises {action!r}, which is not in ACTION_SCHEMA -- a "
                    f"seat cannot emit an action the writer does not declare"))
    for action in sorted(demanded - produced):
        out.append(Finding(
            "contracts-cover-verdict", "gates/verdict.py MUST_HAVE",
            f"demands {action!r} of every run that shape, and no "
            f"agents/*/contract.yaml produces it -- an enforced requirement "
            f"with no owner and no instruction is a ghost"))
    return out


# ── 5. a command a worker is told to run exists and is runnable ─────────────
#
# `bin/mc` was once faked by a run that could not find the real one (QUANT-18).
# The remedy is the same as for any other claim: the instruction must name
# something in the tree.


def dim_commands_exist() -> list[Finding]:
    out: list[Finding] = []
    for f in agent_prose():
        text = f.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\bbin/([A-Za-z0-9._-]+)", text):
            name = m.group(1)
            path = ROOT / "bin" / name
            where = f"{f.relative_to(ROOT)}:{lineno(text, m.start())}"
            if not path.exists():
                out.append(Finding(
                    "commands-exist", where,
                    f"tells a worker to run bin/{name}, which does not exist"))
            elif path.is_file() and not os.access(path, os.X_OK):
                out.append(Finding(
                    "commands-exist", where,
                    f"tells a worker to run bin/{name}, which is not "
                    f"executable"))
    return out


# ── 6. a definition with no reader is dead code ─────────────────────────────
#
# Import graphs are the wrong tool here: gates are loaded by `pkgutil`, bins
# are run as scripts, and an import-graph check reports seventeen false
# positives on this tree alone. The honest question is the one G30 asks of
# claims -- is the name ever written down anywhere? A dynamically-discovered
# name must appear somewhere a reader can see it (a loader's string, a CLI
# argument, a comment naming the caller). `load_verdict_for` had a comment
# saying "the wrapper calls this" and no wrapper that did.


def dim_no_dead_names() -> list[Finding]:
    defined: dict[str, list[tuple[Path, int]]] = {}
    for p in code_files():
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as exc:
            raise AuditUnavailable(f"{p.relative_to(ROOT)} does not parse: {exc}")
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.setdefault(node.name, []).append((p, node.lineno))

    # Only code counts as a caller. A document that discusses a name -- this
    # file's own commentary included -- would otherwise vouch for it, and the
    # audit would stop reporting the very thing it was written to find.
    corpus: dict[Path, str] = {}
    for p in ROOT.rglob("*"):
        if (not p.is_file() or _skipped(p) or p.suffix not in (".py", ".sh")
                or p.resolve() == Path(__file__).resolve()):
            continue
        corpus[p] = p.read_text(encoding="utf-8", errors="replace")

    out: list[Finding] = []
    for name, locs in sorted(defined.items()):
        if name in PUBLIC or name.startswith("_"):
            continue
        used = sum(len(re.findall(rf"\b{re.escape(name)}\b", t))
                   for t in corpus.values())
        if used > len(locs):
            continue
        where = ", ".join(f"{p.relative_to(ROOT)}:{n}" for p, n in locs)
        out.append(Finding(
            "no-dead-names", where,
            f"{name!r} is defined and never written anywhere else in the "
            f"repo -- no caller names it"))
    return out


DIMENSIONS = (
    ("spec-covers-gates", dim_spec_covers_gates),
    ("counts-are-correct", dim_counts_are_correct),
    ("links-resolve", dim_links_resolve),
    ("contracts-cover-verdict", dim_contracts_cover_verdict),
    ("commands-exist", dim_commands_exist),
    ("no-dead-names", dim_no_dead_names),
)


def audit() -> list[Finding]:
    out: list[Finding] = []
    for _name, fn in DIMENSIONS:
        out.extend(fn())
    return out


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        print(__doc__ or "")
        return 0
    try:
        findings = audit()
    except AuditUnavailable as exc:
        print(f"harness_audit: cannot run: {exc}", file=sys.stderr)
        return 2
    for f in findings:
        print(f)
    if findings:
        print(f"\nharness_audit: {len(findings)} finding(s) across "
              f"{len({f.dim for f in findings})} dimension(s)",
              file=sys.stderr)
        return 1
    print(f"harness_audit: clean ({len(DIMENSIONS)} dimensions)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
