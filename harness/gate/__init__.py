"""Hard gates for the quant platform harness.

Each module in this package is one gate, executable on its own and loadable as
`gate.<name>`. The contract is in `_lib.py`; the normative description of what
each gate refuses is in `harness/rules/agent-quantities-principles.md`.

Importing this package puts the harness root on `sys.path` so `gate.*` resolves
whether a gate is run as a script or imported by `verdict.py` / `finalize.py`.
"""

from __future__ import annotations

import sys
from pathlib import Path

_HARNESS_ROOT = Path(__file__).resolve().parent.parent
if str(_HARNESS_ROOT) not in sys.path:
    sys.path.insert(0, str(_HARNESS_ROOT))
