#!/usr/bin/env python3
"""Plan intake: mechanically read an issue description against the section-name
contract and produce the one-round checklist.

Why a tool and not prompt prose: G21 has 188 bytes of headroom left in `plan`,
and this is a multi-step flow (read the body -> fill what is derivable -> gather
the gaps into ONE Chinese list -> post it -> wait -> come back and write all).
A flow does not belong in the prompt; the prompt keeps one line pointing here.
Same move as `orch-reconcile`, which keeps the dispatch loop out of the
orchestrator's prompt.

What this does NOT do: it never writes the description body. The reader of the
description is a human, so a human holds write authority — `plan` must not
rewrite a human's original text. This tool only reads it and reports gaps.

Section names come from `$HARNESS_ROOT/templates/issue-description.md`. A
renamed section is one we stop reading: it becomes free prose and we say so,
rather than inventing an acceptance list from it.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

#: The five required sections, in the order the template lists them.
REQUIRED_SECTIONS = ("目标", "交付物", "完成定义", "边界", "红线")

#: Optional sixth. Never a checklist item — an absent optional section is not a
#: gap the human has to close before planning can proceed.
OPTIONAL_SECTIONS = ("实施时定稿项",)

SECTION_HEADINGS = REQUIRED_SECTIONS + OPTIONAL_SECTIONS

#: The three sections whose filled state is plan-equivalence. A description
#: that already says what must be true (完成定义), what must not be touched
#: (边界) and what must never happen (红线) is a spec a worker can execute
#: against; the cut is then bookkeeping, not design. G25 accepts this marker
#: instead of a `plan_finalized`, and it is produced here by reading the text
#: -- never by an agent declaring itself a small change.
PLAN_EQUIVALENT_SECTIONS = ("完成定义", "边界", "红线")

#: A level-2 heading. Only `##` starts a section; `###` is body text. Trailing
#: hashes and whitespace are tolerated (`## 目标 ##` is the same heading).
H2_RE = re.compile(r"^##\s+(.+?)\s*#*\s*$")

#: An angle-bracket span: `<一两句话…>`, `<这一条解决什么>`, …
SPAN_RE = re.compile(r"<([^<>]{1,120})>")

#: A character that is neither ASCII nor whitespace. The template writes its
#: placeholders in Chinese (`<这一条解决什么>`, `<判据>`), so "carries non-ASCII
#: text" is what marks a span as scaffolding. `<T>` and `<issue-id>` are code
#: tokens and stay content; `<->` and `<,>` are notation and stay content too.
#: A predicate rather than a character class: the class is easy to over-escape.
def _has_non_ascii_text(s: str) -> bool:
    return any(ord(ch) > 127 and not ch.isspace() for ch in s)


#: Unfilled markers people leave in a body. They are ASCII, so the "template
#: prose is Chinese" rule alone would call `<TODO>` content. Keep this to
#: unambiguous markers — `<T>` and `<issue-id>` must stay content.
UNFILLED_MARKERS = {"TODO", "TBD", "FIXME", "XXX", "待定", "待补", "待定稿", "占位"}


def _is_unfilled_span(content: str) -> bool:
    """A span left open: template prose (Chinese), or a marker like `<TODO>`."""
    stripped = content.strip()
    if stripped.upper() in {m.upper() for m in UNFILLED_MARKERS} or stripped in UNFILLED_MARKERS:
        return True
    # Deliberately NOT "has no ASCII word character": that reads `<->` and
    # `<, >` as scaffolding and reports a gap the human never had to fill. The
    # template writes its placeholders in Chinese, so "carries non-ASCII text"
    # is the signal. A span of only symbols and whitespace is notation or a
    # code token.
    return _has_non_ascii_text(content)


def is_placeholder_line(line: str) -> bool:
    """True when the line still carries an unfilled template span.

    A bare `TODO` / `TBD` / `待定` is a placeholder too. `UNFILLED_MARKERS`
    used to be consulted only for text *inside* `<...>`, so a section whose
    body was just `TODO` had no span, was not one of the template's scaffold
    lines, and was scored `filled` -- a false green in the tool whose whole
    job is to say "this is not written yet".
    """
    if any(_is_unfilled_span(m.group(1)) for m in SPAN_RE.finditer(line)):
        return True
    stripped = line.strip()
    return stripped.upper() in {m.upper() for m in UNFILLED_MARKERS} or stripped in UNFILLED_MARKERS


def template_path() -> Path | None:
    """`templates/issue-description.md`, resolved from this file's location so
    the answer does not depend on the caller's cwd."""
    p = Path(__file__).resolve().parent.parent / "templates" / "issue-description.md"
    return p if p.is_file() else None


def load_template_scaffold() -> set[str]:
    """Lines the template itself ships inside its fenced skeleton.

    A line the template authors is scaffolding even with no angle-bracket span
    in it — an untouched `## 边界` left as the template's own note line is not
    content. Deriving these from the template keeps this from becoming a third
    hardcoded copy of the template's prose: edit the template and the rule
    follows, with nothing to remember to sync.
    """
    path = template_path()
    if path is None:
        return set()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return set()
    m = re.search(r"```markdown\n(.*?)\n```", text, re.S)
    if not m:
        return set()
    return {ln.strip() for ln in m.group(1).splitlines() if ln.strip()}


#: Cached once; the template does not change under a running process.
_SCAFFOLD: set[str] | None = None


def _scaffold() -> set[str]:
    global _SCAFFOLD
    if _SCAFFOLD is None:
        _SCAFFOLD = load_template_scaffold()
    return _SCAFFOLD


# ── pure functions ───────────────────────────────────────────────────────────


def parse_sections(text: str) -> dict[str, str]:
    """Split a description body into {section name: body}.

    Only the six contract names are captured. Any other `##` heading is free
    prose: it terminates the section above it and its own body is dropped —
    which is exactly the "a renamed section is one you stop reading" rule.

    >>> parse_sections("## 目标\\n\\n做 X\\n")["目标"].strip()
    '做 X'
    """
    out: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if current in SECTION_HEADINGS:
            out[current] = "\n".join(buf)

    for line in text.splitlines():
        m = H2_RE.match(line)
        if m:
            flush()
            current = m.group(1).strip()
            buf = []
            continue
        if current is not None:
            buf.append(line)
    flush()
    return out


def section_status(body: str, known: set[str] | None = None) -> str:
    """One of 'missing' | 'placeholder' | 'filled'.

    'missing' is an absent or blank body. 'placeholder' is body that is still
    template scaffolding — angle-bracket spans and lines the template itself
    ships. 'filled' has real content.

    `known` is the template's scaffolding lines; `None` loads them from the
    template. Pass an explicit set to decide from the span rule alone.

    >>> section_status("")
    'missing'
    """
    known = _scaffold() if known is None else known
    lines = [ln for ln in body.splitlines() if ln.strip()]
    if not lines:
        return "missing"
    # Two different things, and mixing them up produced both a false red and a
    # false green. The template's own scaffold lines are *ignorable*: a person
    # who pastes the skeleton and fills the bullets but keeps the leading
    # sentence has written the section. An unfilled span or a bare `TODO` is a
    # placeholder, and one unfilled sibling must not be excused by a real line
    # next to it.
    content = [ln for ln in lines if ln.strip() not in known]
    if not content:
        return "placeholder"
    return "placeholder" if any(is_placeholder_line(ln) for ln in content) else "filled"


def build_checklist(parsed: dict[str, str], known: set[str] | None = None) -> list[str]:
    """The one-round checklist: one Chinese line per required section that is
    missing or still a placeholder. Optional sections never appear.

    This is a list of LINES, not a comment. `post-comment` is the only legal
    comment path and owns the terminal-comment shape (`## 结论` opener).

    >>> build_checklist({}, known=frozenset())[0]
    '目标 — 整段缺失，请补'
    """
    out: list[str] = []
    for name in REQUIRED_SECTIONS:
        status = section_status(parsed.get(name, ""), known)
        if status == "filled":
            continue
        if status == "missing":
            out.append(f"{name} — 整段缺失，请补")
        else:
            out.append(f"{name} — 仍是模板占位，请替换成实际内容")
    return out


# ── self-test ────────────────────────────────────────────────────────────────

FAILURES = 0


def check(label: str, got, want) -> None:
    global FAILURES
    if got == want:
        print(f"ok   {label}")
        return
    FAILURES += 1
    print(f"FAIL {label}: got {got!r} want {want!r}")


def self_test() -> int:
    """Pure-function fixtures. Labels name the failure shape, not the function."""
    global FAILURES
    FAILURES = 0

    # ── parse_sections ────────────────────────────────────────────────────
    check("a contract heading is captured",
          parse_sections("## 目标\n\n做 X\n")["目标"].strip(), "做 X")

    check("a renamed section is free prose",
          "完成定义" in parse_sections("## 完成判据\n\n逐条跑命令\n"), False)

    check("an unknown h2 terminates the section above it",
          parse_sections("## 目标\n\n做 X\n## 背景\n\n长篇\n## 红线\n\n不许\n")["目标"].strip(),
          "做 X")

    check("and the unknown heading's body is dropped",
          "背景" in parse_sections("## 目标\n\n做 X\n## 背景\n\n长篇\n"), False)

    check("an h3 does not terminate a section",
          parse_sections("## 目标\n\n做 X\n### 小节\n\n还在目标里\n")["目标"].strip(),
          "做 X\n### 小节\n\n还在目标里")

    check("prose before the first heading is ignored",
          parse_sections("随便写点\n## 目标\n\n做 X\n").get("随便写点"), None)

    check("trailing hashes are not part of the name",
          "目标" in parse_sections("## 目标 ##\n\n做 X\n"), True)

    check("a body-only description yields no sections",
          parse_sections("没有一个段名，全是自由散文"), {})

    # ── section_status ────────────────────────────────────────────────────
    check("an absent body is missing", section_status(""), "missing")
    check("a blank body is missing", section_status("\n  \n"), "missing")
    check("a bare placeholder is not filled",
          section_status("<一两句话：这一单要变成什么。>"), "placeholder")
    check("a bulleted placeholder is not filled",
          section_status("- `path/to/file.py` — <这一条解决什么>"), "placeholder")
    check("real content is filled", section_status("做 X，改 Y。"), "filled")
    check("template notes are not content",
          section_status("<可选。还没定、但不阻塞开工的点。写清谁来定。>"), "placeholder")
    check("template prose under a placeholder still counts as unfilled",
          section_status("逐条**可验证**。每条都要写清「跑什么命令」。\n"
                         "\n"
                         "- [ ] <判据> — `uv run pytest`，期望 5 passed"),
          "placeholder")
    check("a real line does not excuse an unfilled sibling",
          section_status("- `a.py` — 改 X\n- `b.py` — <测什么>"), "placeholder")
    # A body of pure instructional prose has no angle-bracket span, so the span
    # rule alone calls it filled. That is the same false green in another dress:
    # an untouched `## 边界` left as the template's note line reads as done.
    check("instruction prose alone is not content",
          section_status("**这一单不做什么。** 没有边界，plan 就会替你把范围切大。",
                         known={"**这一单不做什么。** 没有边界，plan 就会替你把范围切大。"}),
          "placeholder")
    check("and the same line is content when it is not template scaffolding",
          section_status("**这一单不做什么。** 不动 core/。",
                         known={"**这一单不做什么。** 没有边界，plan 就会替你把范围切大。"}),
          "filled")
    # An unfilled marker carries ASCII, so the "no ASCII word" rule alone calls
    # `<TODO>` content. It is the most common way a body is left open.
    check("an unfilled marker is not content",
          section_status("交付物：<TODO>", known=frozenset()), "placeholder")
    check("a bare type parameter is content",
          section_status("改 `Optional[T]`，返回 <T>", known=frozenset()), "filled")
    # Notation is content. A span of only symbols and whitespace (`<->`) is not
    # template prose — the template writes its placeholders in Chinese.
    check("comparison notation is content",
          section_status("使用 <-> 连接两端", known=frozenset()), "filled")
    check("a spaced comparison is content",
          section_status("x < > y 不成立", known=frozenset()), "filled")
    check("a punctuation-only span is content",
          section_status("值域 <,> 未定", known=frozenset()), "filled")
    check("a code token is content",
          section_status("字段类型是 <issue-id>", known=frozenset()), "filled")

    # ── build_checklist ───────────────────────────────────────────────────
    check("an empty description asks for everything",
          build_checklist({}),
          ["目标 — 整段缺失，请补", "交付物 — 整段缺失，请补",
           "完成定义 — 整段缺失，请补", "边界 — 整段缺失，请补",
           "红线 — 整段缺失，请补"])

    check("a placeholder is reported as a placeholder, not missing",
          build_checklist({"目标": "<一两句话>"}),
          ["目标 — 仍是模板占位，请替换成实际内容", "交付物 — 整段缺失，请补",
           "完成定义 — 整段缺失，请补", "边界 — 整段缺失，请补",
           "红线 — 整段缺失，请补"])

    check("a filled section is not asked for",
          "目标" in "".join(build_checklist({"目标": "做 X。"})), False)

    check("the optional section is never asked for",
          any("实施时定稿项" in line for line in build_checklist({})), False)

    check("an all-filled description yields an empty checklist",
          build_checklist({"目标": "做 X。", "交付物": "a.py", "完成定义": "跑 ruff",
                           "边界": "不动 B。", "红线": "不许 C。"}),
          [])

    # ── plan_equivalent ───────────────────────────────────────────────────
    # The three that count are the spec, not the goal. A description can say
    # what it wants and still have no idea what it may not touch.
    FULL = {"完成定义": "跑 ruff", "边界": "不动 B。", "红线": "不许 C。"}
    check("完成定义+边界+红线 all filled is plan-equivalent",
          plan_equivalent(dict(FULL)), True)
    check("a goal and a deliverable are not plan-equivalence",
          plan_equivalent({"目标": "做 X。", "交付物": "a.py"}), False)
    check("one missing sibling vetoes the whole thing",
          plan_equivalent({"完成定义": "跑 ruff", "边界": "不动 B。"}), False)
    check("a placeholder is not filled",
          plan_equivalent({"完成定义": "<逐条跑命令>", "边界": "不动 B。",
                           "红线": "不许 C。"}), False)

    return 1 if FAILURES else 0


def plan_equivalent(parsed: dict[str, str]) -> bool:
    """True when the description already carries the plan's substance.

    Only these three, and only when all three are filled. `目标` and `交付物`
    are the same thing said twice at different grain, so they do not count:
    a description can state a goal and still have no idea what it may not
    touch. Filled means filled -- an untouched template note line is not.
    """
    return all(section_status(parsed.get(name, "")) == "filled"
               for name in PLAN_EQUIVALENT_SECTIONS)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bin/plan-intake",
                               description=__doc__.splitlines()[0])
    p.add_argument("--description-file",
                   help="issue description body to read (default: stdin)")
    p.add_argument("--json", action="store_true",
                   help="machine-readable report instead of the checklist")
    p.add_argument("--self-test", action="store_true",
                   help="run the pure-function fixtures")
    p.add_argument("--workspace",
                   help="with --issue-key: record plan_equivalence on the trace")
    p.add_argument("--issue-key",
                   help="issue to record plan_equivalence for")
    a = p.parse_args(argv)

    if a.self_test:
        return self_test()

    # Both branches pin UTF-8 and map a decode failure to 2, never to 1: exit 1
    # is the verdict "gaps remain", and a caller reading the code as a verdict
    # must not see a crash land in the same bucket as a real gap list.
    # UnicodeDecodeError is a ValueError, so `except OSError` alone misses it.
    if a.description_file:
        try:
            with open(a.description_file, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            print(f"plan-intake: cannot read {a.description_file}: {exc}",
                  file=sys.stderr)
            return 2
    else:
        try:
            text = sys.stdin.buffer.read().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"plan-intake: cannot read stdin: {exc}", file=sys.stderr)
            return 2

    parsed = parse_sections(text)
    checklist = build_checklist(parsed)
    equivalent = plan_equivalent(parsed)

    if bool(a.workspace) != bool(a.issue_key):
        print("plan-intake: --workspace and --issue-key must be provided together",
              file=sys.stderr)
        return 2

    if a.workspace and a.issue_key and equivalent:
        # The marker is produced here, by reading the text -- that is the
        # whole point. G25 refuses a plan-less run unless this exists, and an
        # agent that could declare itself "a small change" would make the
        # exception the rule. `writeback` is where a fact about the issue
        # lives, and it already carries `issue_id`.
        writer = Path(__file__).resolve().parent.parent / "tools" / "trace_writer.py"
        cmd = [sys.executable, str(writer),
               "emit", "--workspace", a.workspace, "--phase", "P0", "--actor", "plan",
               "--action", "writeback",
               "--data", json.dumps({"field": "plan_equivalent", "value": "true",
                                     "target": a.issue_key, "issue_id": a.issue_key},
                                    ensure_ascii=False)]
        if subprocess.run(cmd, stdout=subprocess.DEVNULL).returncode != 0:
            return 2

    if a.json:
        print(json.dumps({
            "sections": {name: section_status(parsed.get(name, ""))
                         for name in SECTION_HEADINGS},
            "checklist": checklist,
            "plan_equivalent": equivalent,
        }, ensure_ascii=False, indent=2))
    else:
        for line in checklist:
            print(line)

    # Exit 0 only when every required section is filled. 1 means gaps remain —
    # the same contract as a gate, so Step 4's check can call this and get a
    # verdict without re-deriving the rules. 2 is usage/IO error.
    return 1 if checklist else 0


if __name__ == "__main__":
    sys.exit(main())
