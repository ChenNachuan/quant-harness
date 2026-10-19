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

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case,
    GateResult,
    assemble_prompt,
    iter_agent_dirs,
    run_cli,
)

GATE_ID = "G22"
GATE_NAME = "contract_wired"
GATE_OWNERS = ("orchestrator",)
GATE_STOPS = "a contract nobody checks, or a role nobody declared an interface for"
BOUNCE_TARGET = "human"

REQUIRED_SECTIONS = ("inputs_required", "produces_required", "hand_off_to")
CALL_MARKERS = ("gates/contract.py", "gates/contract ")

_PLANNED_HAND_OFFS: list[dict] = []


def _hand_off_targets(text: str) -> list[str]:
    """The names under `hand_off_to:`, taken as the indented list below it."""
    out: list[str] = []
    in_section = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if indent == 0:
            in_section = stripped.rstrip() == "hand_off_to:"
            continue
        if in_section and stripped.startswith("- "):
            out.append(stripped[2:].strip())
    return out


def _planned(today: str) -> set[str]:
    """Hand-offs to a not-yet-built role that are still within their window."""
    import datetime as _dt

    out = set()
    for w in _PLANNED_HAND_OFFS:
        exp = str(w.get("expires_at", ""))
        if not exp or exp >= today:
            out.add(str(w.get("target")))
        else:
            out.add(f"EXPIRED:{w.get('target')}:{exp}")
    return out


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

    today = today or _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    problems: list[str] = []
    names = {d.name for d in agent_dirs}
    planned = _planned(today)

    if not any(m in prefix_text for m in CALL_MARKERS):
        problems.append(
            "the shared prompt prefix never calls gates/contract.py — a "
            "contract nobody runs is a contract nobody has"
        )

    for expired in sorted(x for x in planned if x.startswith("EXPIRED:")):
        problems.append(
            f"planned hand-off allowance expired ({expired.split(':', 2)[1]} "
            f"after {expired.split(':', 2)[2]}) — build it or drop it from the contracts"
        )
    planned = {x for x in planned if not x.startswith("EXPIRED:")}

    for d in agent_dirs:
        path = d / "contract.yaml"
        if not path.is_file():
            problems.append(f"{d.name}: no contract.yaml")
            continue

        text = path.read_text(encoding="utf-8")
        for section in REQUIRED_SECTIONS:
            if f"{section}:" not in text:
                problems.append(f"{d.name}: contract has no {section}")

        for target in _hand_off_targets(text):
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


def check(events: list[dict], workspace=None) -> GateResult:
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
                           "--phase pre before you start") -> Case:
        def probe(_events, _ws, _d=dirs, _p=prefix):
            problems = find_unwired(_d, lambda d: d._prompt, _p)
            return GateResult(gate=GATE_ID, passed=not problems,
                              evidence="; ".join(problems) or "wired")

        return Case(label, [], expect_pass, check_fn=probe)

    good = _Dir("dev", {
        "contract.yaml": "name: dev\ninputs_required: []\nproduces_required: []\n"
                         "hand_off_to:\n  - test\n",
    }, "run python3 gates/contract.py --agent dev --phase pre")
    no_contract = _Dir("test", {}, "run python3 gates/contract.py --phase post")
    bad_target = _Dir("plan", {
        "contract.yaml": "name: plan\ninputs_required: []\nproduces_required: []\n"
                         "hand_off_to:\n  - ghost\n",
    }, "python3 gates/contract.py --phase post")

    return [
        make("wired", [good, _Dir("test", {"contract.yaml": "name: test\ninputs_required: []\nproduces_required: []\nhand_off_to:\n  - dev\n"}, "python3 gates/contract.py --phase pre")], True),
        make("no-contract", [no_contract], False),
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
