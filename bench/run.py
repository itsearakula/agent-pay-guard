#!/usr/bin/env python3
"""Convenience wrapper: ``python bench/run.py --models mock`` == ``python -m agent_pay_guard.bench``.

Works from a clone without installing (adds ``src`` to sys.path).
"""

import sys
from pathlib import Path

src = Path(__file__).resolve().parent.parent / "src"
if src.is_dir():
    sys.path.insert(0, str(src))

from agent_pay_guard.bench.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
