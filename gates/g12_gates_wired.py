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
    assemble_prompt_owner_layers,
    gate_mentioned,
    iter_agent_dirs,
    iter_gate_modules,
    run_cli,
    filter_issue_events, _issue_key_of,
)

GATE_ID = "G12"
GATE_NAME = "phase_gates_actually_invoked"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "a gate described in prose but never invoked from the prompt"
BOUNCE_TARGET = "human"

# Interpreter + a gates/gNN path, or one of the flags that only a real run
# takes. The old set contained bare `sh` and a lone backtick, so English prose
# ("we push the diff", "a span in `code`") read as a command line -- exactly
# the false positive G12 exists to refuse, inverted.
COMMAND_SHAPED = re.compile(
    r"(?:python3?|bash|sh)\s+\S*gates/g\d{2}|--workspace|--trace"
)
CHECKLIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+(?:\[[ xX]\]\s*)?")


def _invoked(text: str, gate_id: str, module: str) -> bool:
    """True when the gate appears on a line that looks like a command.

    The "named" set is `_lib.gate_mentioned` -- the same three forms G11
    recognises, no wider and no narrower. Only the command shape is extra:
    the whole point is that someone can copy the line and run it. A prose
    mention is not a wire.
    """
    for line in text.splitlines():
        if not gate_mentioned(line, gate_id, module):
            continue
        if COMMAND_SHAPED.search(line):
            return True
        dotted = module.replace(".", "/")
        if (dotted in line or f"{dotted}.py" in line) and (
            CHECKLIST_ITEM.match(line) or line.strip().startswith(("gates/", "./gates/"))
        ):
            return True
    return False


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del events
    problems: list[str] = []
    wired_count = 0

    prompts: dict[str, str] = {}
    for d in iter_agent_dirs():
        try:
            prompts[d.name] = assemble_prompt_owner_layers(d)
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
            # Same predicate as `_invoked`'s named half. The old `gid in text
            # or modname in text` was a bare substring and did not recognise
            # the path form, so a prompt that wrote `gates/g09_plan_vs_diff`
            # with no command was neither wired nor a problem -- it fell
            # through the net as silence.
            if gate_mentioned(text, gid, modname):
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
