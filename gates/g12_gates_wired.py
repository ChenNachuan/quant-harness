#!/usr/bin/env python3
"""G12 — naming a gate is not calling it.

G11 asks whether a prompt mentions its gates. This gate asks the sharper
question: does the prompt show a *command*? Prose that says "we check the diff
against the plan (G9)" and then never runs `gates/g09_plan_vs_diff` is exactly
the PAS-848 failure in a softer costume — the check is described, not wired.

A reference counts as wired only when it appears in a command-shaped context:
a line carrying `python3`, `bash`, `--workspace`, `--trace`, or backticks.

Refuses: a gate whose only presence in an owner's prompt is prose.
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
    iter_gate_modules,
    run_cli,
)

GATE_ID = "G12"
GATE_NAME = "phase_gates_actually_invoked"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "a gate described in prose but never invoked from the prompt"
BOUNCE_TARGET = "human"

COMMAND_SHAPED = re.compile(
    r"python3|python |bash |sh |\-\-workspace|\-\-trace|`|\$ "
)
CHECKLIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+(?:\[[ xX]\]\s*)?")


def _invoked(text: str, gate_id: str, module: str) -> bool:
    """True when the gate appears on a line that looks like a command.

    `mod.__name__` is dotted; prompts write `gates/gNN_name.py`. Both forms are
    matched so a prompt cannot dodge this gate by picking the other spelling.

    Three shapes count: a line with an interpreter or a flag; a bare path; and
    a checklist item naming the path. A checklist item naming only the gate id
    is prose — the whole point is that someone can copy the line and run it.
    """
    dotted = module.replace(".", "/")
    path_forms = (dotted, f"{dotted}.py")
    for line in text.splitlines():
        named = gate_id in line or dotted in line
        if not named:
            continue
        if COMMAND_SHAPED.search(line):
            return True
        if any(f in line for f in path_forms):
            if CHECKLIST_ITEM.match(line) or line.strip().startswith(("gates/", "./gates/")):
                return True
    return False


def check(events: list[dict], workspace=None) -> GateResult:
    del events
    problems: list[str] = []
    wired_count = 0

    prompts: dict[str, str] = {}
    for d in iter_agent_dirs():
        try:
            prompts[d.name] = assemble_prompt(d)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"cannot assemble prompt for {d.name}: {exc}")

    for mod in iter_gate_modules():
        gid = getattr(mod, "GATE_ID", "?")
        modname = mod.__name__
        owners = tuple(getattr(mod, "GATE_OWNERS", ()) or ())
        for owner in owners:
            text = prompts.get(owner, "")
            if _invoked(text, gid, modname):
                wired_count += 1
                continue
            if gid in text or modname in text:
                problems.append(
                    f"{gid} is named by {owner!r} but never invoked — "
                    f"prose is not a wire"
                )
            # Not naming it at all is G11's finding, not this one.

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="put a real command in the prompt: "
                 "`python3 gates/gNN_….py --workspace .`",
            detail={"problems": problems, "wired": wired_count},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence=f"{wired_count} owner/gate pair(s) show a real invocation")


def self_test() -> list[Case]:
    def probe_with(prompt: str):
        def probe(_events, _ws, _p=prompt):
            if _invoked(_p, "G9", "gates.g09_plan_vs_diff"):
                return GateResult(gate=GATE_ID, passed=True, evidence="invoked")
            return GateResult(gate=GATE_ID, passed=False,
                              evidence="named in prose only" if "G9" in _p
                              else "not present")
        return probe

    return [
        Case("invoked-with-python3", [], True,
             check_fn=probe_with("run `python3 gates/g09_plan_vs_diff.py --workspace .`")),
        Case("invoked-as-path", [], True,
             check_fn=probe_with("- [ ] gates/g09_plan_vs_diff")),
        Case("named-in-prose-only", [], False,
             check_fn=probe_with("We check the diff against the plan (G9) before stopping.")),
        Case("absent", [], False,
             check_fn=probe_with("nothing about gates here")),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
