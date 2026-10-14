#!/usr/bin/env python3
"""G22 — the contracts are wired, not decorative.

PAS-848/850: `develop.py`, `ac_satisfaction.py` and `realtime_verify.py`
implemented complete phase gates and the dev prompt never called any of them.
The agent walked past every one. A contract that is written and never checked
is that same failure wearing a better costume.

So this gate checks the wiring itself. Every role that has a `contract.yaml`
must have a prompt that calls `gate/contract.py`, and every role must have a
contract in the first place — a role with no declared interface is a role
whose handoffs nobody can verify.

Refuses: a role with no contract.yaml · a contract missing its required
sections · a role whose prompt never calls `gate/contract.py` · a contract
whose `hand_off_to` names a role that does not exist.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gate._lib import (  # noqa: E402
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
CALL_MARKERS = ("gate/contract.py", "gate/contract ")

# Hand-offs to a role that does not exist yet, time-boxed. The alternative is
# either dropping the intent (and nothing forcing it back) or leaving it
# unwired forever. Same reasoning as G11's orphan allowances.
_PLANNED_HAND_OFFS: list[dict] = [
    {"target": "finalize", "issue_id": "v3-finalize",
     "expires_at": "2026-12-31",
     "reason": "the finalize role is designed and not yet built. It is the "
               "only seat allowed to merge or write `done`, so the contracts "
               "that should hand to it declare that now rather than adding "
               "it back by hand later."},
]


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


def find_unwired(agent_dirs, assemble, today: str | None = None) -> list[str]:
    """Every role whose contract is missing, incomplete, or uncalled."""
    import datetime as _dt

    today = today or _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    problems: list[str] = []
    names = {d.name for d in agent_dirs}
    planned = _planned(today)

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

        try:
            prompt = assemble(d)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{d.name}: cannot assemble a prompt ({exc})")
            continue
        if not any(m in prompt for m in CALL_MARKERS):
            problems.append(
                f"{d.name}: prompt never calls gate/contract.py — a contract "
                f"nobody runs is a contract nobody has"
            )
    return problems


def check(events: list[dict], workspace=None) -> GateResult:
    del events, workspace  # inspects the harness, not a run
    problems = find_unwired(list(iter_agent_dirs()), assemble_prompt)
    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="add the contract, or add the pre/post call to the role's "
                 "instructions.md — `python3 gate/contract.py --agent <you> "
                 "--phase pre` before work, `--phase post` before handing off",
            detail={"problems": problems, "bounce_to": "human"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(list(iter_agent_dirs()))} role(s), every contract present and called",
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

    def make(label: str, dirs, expect_pass: bool) -> Case:
        def probe(_events, _ws, _d=dirs):
            problems = find_unwired(_d, lambda d: d._prompt)
            return GateResult(gate=GATE_ID, passed=not problems,
                              evidence="; ".join(problems) or "wired")

        return Case(label, [], expect_pass, check_fn=probe)

    good = _Dir("dev", {
        "contract.yaml": "name: dev\ninputs_required: []\nproduces_required: []\n"
                         "hand_off_to:\n  - test\n",
    }, "run python3 gate/contract.py --agent dev --phase pre")
    no_contract = _Dir("test", {}, "run python3 gate/contract.py --phase post")
    uncalled = _Dir("review", {
        "contract.yaml": "name: review\ninputs_required: []\nproduces_required: []\n"
                         "hand_off_to:\n  - dev\n",
    }, "review the diff carefully")
    bad_target = _Dir("plan", {
        "contract.yaml": "name: plan\ninputs_required: []\nproduces_required: []\n"
                         "hand_off_to:\n  - ghost\n",
    }, "python3 gate/contract.py --phase post")

    return [
        make("wired", [good, _Dir("test", {"contract.yaml": "name: test\ninputs_required: []\nproduces_required: []\nhand_off_to:\n  - dev\n"}, "python3 gate/contract.py --phase pre")], True),
        make("no-contract", [no_contract], False),
        make("contract-never-called", [uncalled], False),
        make("hand-off-to-a-non-role", [bad_target], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
