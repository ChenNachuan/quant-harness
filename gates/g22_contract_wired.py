#!/usr/bin/env python3
"""G22 — the contracts are wired, not decorative.

PAS-848/850: `develop.py`, `ac_satisfaction.py` and `realtime_verify.py`
implemented complete phase gates and the dev prompt never called any of them.
The agent walked past every one. A contract that is written and never checked
is that same failure wearing a better costume.

So this gate checks the wiring itself. The contract gate is invoked from
`prompts/_prefix.core.md`, once, for every role — that is the mechanism, one
place rather than seven copies of the same instruction. So the wiring check
belongs there, against the shared prefix, and this gate says so plainly rather
than claiming a per-role check it cannot perform: the assembled prompt always
carries the prefix, so "does this role's assembled prompt call contract.py"
could never fail. What it can fail on is the prefix losing the line.

Per role, what is genuinely per-role is checked: the contract exists, declares
its interface, and hands off to roles that exist.

Refuses: the shared prefix never calls `gates/contract.py` · a role with no
contract.yaml · a contract missing its required sections · a contract whose
`hand_off_to` names a role that does not exist · no agent templates in view.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case,
    GateResult,
    assemble_prompt,
    iter_agent_dirs,
    live_allowance,
    run_cli,
    filter_issue_events, _issue_key_of,
)

GATE_ID = "G22"
GATE_NAME = "contract_wired"
GATE_OWNERS = ("orchestrator",)
GATE_STOPS = "a contract nobody checks, or a role nobody declared an interface for"
BOUNCE_TARGET = "human"

REQUIRED_SECTIONS = ("inputs_required", "produces_required", "hand_off_to")
CALL_MARKERS = ("gates/contract.py", "gates/contract ")

#: Sections that must name something. `inputs_required` may legitimately be
#: empty — dev-debug arrives with nothing upstream, the bounce is its input —
#: so "non-empty" is not a uniform rule and pretending it is would be a false
#: red on a real contract.
NONEMPTY_SECTIONS = ("produces_required", "hand_off_to")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_contract(text: str, path: str) -> dict:
    """The one YAML read of a contract, shared by every check below.

    `sync_agents.parse_template` is this tree's YAML reader — contract.py
    already loads contracts through it, so there is one parser and not two.
    """
    import importlib.util as _ilu

    root = Path(__file__).resolve().parent.parent
    spec = _ilu.spec_from_file_location("sync_agents",
                                        root / "scripts" / "sync-agents.py")
    if spec is None or spec.loader is None:
        raise ValueError(f"{path}: cannot load the template reader")
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    doc = mod.parse_template(text, path)
    return doc if isinstance(doc, dict) else {}


def section_problems(text: str, path: str) -> list[str]:
    """Which required sections are missing, hollow, or not a list?

    A section is a **top-level key holding a list**. `produces_required` and
    `hand_off_to` must also be non-empty: a role that declares no outputs is a
    contract nobody can check, which is exactly what this gate exists to
    refuse. `inputs_required` may be empty.
    """
    try:
        doc = _parse_contract(text, path)
    except Exception as exc:  # noqa: BLE001 - an unreadable contract is a finding
        return [f"contract cannot be parsed: {exc}"]

    out: list[str] = []
    for section in REQUIRED_SECTIONS:
        if section not in doc:
            out.append(f"contract has no {section}")
            continue
        rows = doc[section]
        if not isinstance(rows, list):
            out.append(f"{section} is not a list")
            continue
        if section in NONEMPTY_SECTIONS and not rows:
            out.append(f"{section} is empty — nothing declared")
    return out


def _hand_off_targets(text: str, path: str = "<contract>") -> list[str]:
    """The names under `hand_off_to`, from the same parse the sections use.

    Hand-rolled line walking used to be a second reader of the same file, and
    the two could disagree about what a contract said.
    """
    try:
        doc = _parse_contract(text, path)
    except Exception:  # noqa: BLE001
        return []
    rows = doc.get("hand_off_to")
    return [str(x) for x in rows] if isinstance(rows, list) else []

_PLANNED_HAND_OFFS: list[dict] = []


def _planned(today) -> tuple[set[str], list[str]]:
    """Hand-offs to a not-yet-built role still within their window.

    Returns `(targets, problems)`. The date question is
    `_lib.live_allowance`, shared with g11's orphan whitelist — the same rule,
    one place. A missing or malformed `expires_at` used to sort as "still
    valid" and made the allowance immortal, which is the whole thing a
    whitelist exists to prevent.
    """
    live, problems = live_allowance(_PLANNED_HAND_OFFS, today)
    return {str(w.get("target")) for w in live}, problems


def find_unwired(agent_dirs, assemble, prefix_text: str = "",
                 today: str | None = None) -> list[str]:
    """Every contract that is missing or incomplete, and any wiring gap.

    The wiring check is on `prefix_text` — the shared prompt prefix, which is
    where the contract gate is actually invoked from. Not per role: the
    assembled prompt always carries the prefix, so a per-role match could not
    have failed, and a check that cannot fail is not a check.
    """
    import datetime as _dt

    # A gate that cannot see its subject is not a pass. An empty role list used
    # to fall through to "0 role(s), every contract present and called" — the
    # vacuous green G24 refuses in its own way ("0 close-out(s), all from the
    # closer is not a pass, it is this gate doing nothing").
    if not agent_dirs:
        return ["no agent templates in view — a contract check run against "
                "nothing is not a pass"]

    import datetime as _dt
    if isinstance(today, str):
        today = _dt.date.fromisoformat(today) if _DATE_RE.match(today) else _dt.date.today()
    today = today or _dt.datetime.now(_dt.timezone.utc).date()
    problems: list[str] = []
    names = {d.name for d in agent_dirs}
    planned, expiry_problems = _planned(today)
    problems.extend(expiry_problems)

    if not any(m in prefix_text for m in CALL_MARKERS):
        problems.append(
            "the shared prompt prefix never calls gates/contract.py — a "
            "contract nobody runs is a contract nobody has"
        )

    for d in agent_dirs:
        path = d / "contract.yaml"
        if not path.is_file():
            problems.append(f"{d.name}: no contract.yaml")
            continue

        text = path.read_text(encoding="utf-8")
        # Parse the contract, don't grep it. `f"{section}:" not in text` is a
        # substring match over the whole file: a comment `# produces_required:`,
        # a string that happens to contain the words, or a top-level key with an
        # empty value all read as "this role declares its outputs". That is the
        # "looks strict, actually zero checking" shape. `sync_agents.parse_template`
        # is the one YAML reader in this tree — contract.py already uses it.
        for problem in section_problems(text, str(path)):
            problems.append(f"{d.name}: {problem}")

        for target in _hand_off_targets(text, str(path)):
            if target and target not in names and target not in planned:
                problems.append(
                    f"{d.name}: hand_off_to names {target!r}, which is not a role"
                )
    return problems


def core_prefix_text() -> str:
    """The shared prompt prefix, or "" when it cannot be read.

    Empty is a finding, not a pass: without it there is no evidence the
    contract gate is invoked at all.
    """
    p = Path(__file__).resolve().parent.parent / "prompts" / "_prefix.core.md"
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del events, workspace  # inspects the harness, not a run
    dirs = list(iter_agent_dirs())
    problems = find_unwired(dirs, assemble_prompt, core_prefix_text())
    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="the contract gate is invoked from prompts/_prefix.core.md "
                 "for every role — restore the line there if it is missing. "
                 "Per-role problems are the contract itself: add the missing "
                 "section, or fix the hand_off_to target.",
            detail={"problems": problems, "bounce_to": "human"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(dirs)} role(s), every contract complete; the shared "
                 f"prefix calls gates/contract.py",
    )


def self_test() -> list[Case]:
    class _Dir:
        def __init__(self, name: str, files: dict[str, str], prompt: str):
            self.name = name
            self._files = files
            self._prompt = prompt

        def __truediv__(self, other):
            return _Path(self._files.get(other), other, self)

    class _Path:
        def __init__(self, content, name, owner):
            self._content = content
            self.name = name
            self._owner = owner

        @property
        def is_file(self):
            return lambda: self._content is not None

        def read_text(self, encoding="utf-8"):
            return self._content or ""

    def make(label: str, dirs, expect_pass: bool,
             prefix: str = "run python3 gates/contract.py --agent <you> "
                           "--phase pre before you start",
             whitelist: list | None = None) -> Case:
        def probe(_events, _ws, _d=dirs, _p=prefix, _w=whitelist):
            saved = _PLANNED_HAND_OFFS[:]
            if _w is not None:
                _PLANNED_HAND_OFFS[:] = _w
            try:
                problems = find_unwired(_d, lambda d: d._prompt, _p)
            finally:
                _PLANNED_HAND_OFFS[:] = saved
            return GateResult(gate=GATE_ID, passed=not problems,
                              evidence="; ".join(problems) or "wired")

        return Case(label, [], expect_pass, check_fn=probe)

    # A real contract names its outputs. `produces_required: []` used to be
    # the "good" fixture here, which is how the hollow shape stayed green.
    real_produces = "produces_required: [{key: out, kind: artifact}]\n"
    good = _Dir("dev", {
        "contract.yaml": "name: dev\ninputs_required: []\n" + real_produces +
                         "hand_off_to:\n  - test\n",
    }, "run python3 gates/contract.py --agent dev --phase pre")
    no_contract = _Dir("test", {}, "run python3 gates/contract.py --phase post")
    bad_target = _Dir("plan", {
        "contract.yaml": "name: plan\ninputs_required: []\n" + real_produces +
                         "hand_off_to:\n  - ghost\n",
    }, "python3 gates/contract.py --phase post")

    # Each hollow contract hands off to a role that IS in view. Otherwise the
    # fixture goes red on "hand_off_to names a non-role" and the section under
    # test is never the reason it failed -- a red for the wrong reason is not a
    # fixture, it is a coincidence.
    def hollow(label: str, body: str):
        body = body.replace("HANDOFF", "test")
        d = _Dir("dev", {"contract.yaml": body},
                 "python3 gates/contract.py --phase pre")
        peer = _Dir("test", {"contract.yaml":
                             "name: test\ninputs_required: []\n"
                             "produces_required: [{key: t, kind: artifact}]\n"
                             "hand_off_to:\n  - dev\n"},
                    "python3 gates/contract.py --phase pre")
        return make(label, [d, peer], False)

    # The counterpart: same contract, section filled in, must pass. Without it
    # a fixture can be red because the whole shape is unusable, not because the
    # section is hollow.
    def filled(label: str, body: str):
        body = body.replace("HANDOFF", "test")
        d = _Dir("dev", {"contract.yaml": body},
                 "python3 gates/contract.py --phase pre")
        peer = _Dir("test", {"contract.yaml":
                             "name: test\ninputs_required: []\n"
                             "produces_required: [{key: t, kind: artifact}]\n"
                             "hand_off_to:\n  - dev\n"},
                    "python3 gates/contract.py --phase pre")
        return make(label, [d, peer], True)

    filled("a-declared-produces-passes",
           "name: dev\ninputs_required: []\n"
           "produces_required: [{key: out, kind: artifact}]\n"
           "hand_off_to:\n  - HANDOFF\n")
    return [
        make("wired", [good, _Dir("test", {"contract.yaml": "name: test\ninputs_required: []\n" + real_produces + "hand_off_to:\n  - dev\n"}, "python3 gates/contract.py --phase pre")], True),
        make("no-contract", [no_contract], False),
        # A section is a TOP-LEVEL KEY holding a non-empty list. The old check
        # was `f"{section}:" not in text` over the whole file, so a comment, a
        # string that happened to contain the words, or an empty `[]` all read
        # as "the contract declares its outputs". That is the consistency.md
        # "looks strict, actually zero checking" shape.
        hollow("comment-is-not-a-section",
               "name: dev\n# produces_required:\ninputs_required: []\n"
               "hand_off_to:\n  - HANDOFF\n"),
        hollow("empty-list-is-not-a-declaration",
               "name: dev\ninputs_required: []\nproduces_required: []\n"
               "hand_off_to:\n  - HANDOFF\n"),
        hollow("bare-key-with-no-value",
               "name: dev\ninputs_required: []\nproduces_required:\n"
               "hand_off_to:\n  - HANDOFF\n"),
        hollow("words-inside-a-string",
               "name: dev\ninputs_required: [\"a produces_required: marker\"]\n"
               "hand_off_to:\n  - HANDOFF\n"),
        # `inputs_required` may legitimately be empty: dev-debug arrives with
        # nothing upstream, the bounce is its input. Requiring non-empty here
        # would be a false red on a real contract.
        filled("empty-inputs-is-legal",
               "name: dev\ninputs_required: []\n"
               "produces_required: [{key: out, kind: artifact}]\n"
               "hand_off_to:\n  - HANDOFF\n"),
        # #140: a whitelist's whole value is a time box. An empty or malformed
        # `expires_at` used to sort as "still valid" and made the allowance
        # immortal -- the twin of g11's #128.
        make("allowance-with-no-expiry-is-not-admitted",
             [good, _Dir("test", {"contract.yaml": "name: test\ninputs_required: []\n" + real_produces + "hand_off_to:\n  - dev\n"}, "python3 gates/contract.py --phase pre")],
             False,
             prefix="python3 gates/contract.py --phase pre",
             whitelist=[{"target": "ghost", "expires_at": ""}]),
        make("allowance-with-malformed-expiry-is-not-admitted",
             [good, _Dir("test", {"contract.yaml": "name: test\ninputs_required: []\n" + real_produces + "hand_off_to:\n  - dev\n"}, "python3 gates/contract.py --phase pre")],
             False,
             prefix="python3 gates/contract.py --phase pre",
             whitelist=[{"target": "ghost", "expires_at": "9999-99-99"}]),
        # The wiring check is on the shared prefix, which is where the call
        # lives. A prefix that lost the line is the PAS-848 failure again.
        make("prefix-never-calls-it", [good], False,
             prefix="run the gates before you close out"),
        make("hand-off-to-a-non-role", [bad_target], False),
        # A gate that cannot see its subject is not a pass. With zero roles in
        # view this used to report "0 role(s), every contract present and
        # called" — the shape G24 refuses in its own way.
        make("nothing-in-view", [], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
