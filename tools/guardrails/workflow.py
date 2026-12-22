#!/usr/bin/env python3
"""Temporary forwarder: the guard moved to tools/countersign/guard.py (`countersign guard`).

Harness sessions started before the move still call this path; it runs the vendored guard with the
same mode and stdin. New sessions in this repository call the installed `countersign guard`.
Removed in #8.
"""

import os
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / "countersign" / "guard.py"
os.execv(sys.executable, [sys.executable, str(ENGINE), *sys.argv[1:]])
