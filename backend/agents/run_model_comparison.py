#!/usr/bin/env python3
"""Backward-compatible entry point for the local evaluation harness.

The 349-line monolith that lived here has been decomposed into the
``backend.benchmark`` package (scenarios, keyword_eval, mock_responses,
reports, cli). This shim keeps existing invocations working:

    python backend/agents/run_model_comparison.py --data-dir ./Oct1_data
    python -m backend.agents.run_model_comparison --data-dir ./Oct1_data
"""

import sys
from pathlib import Path

if __package__ in (None, ""):
    # Executed as a script path: make the repository root importable.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.benchmark.cli import main  # pylint: disable=wrong-import-position

if __name__ == "__main__":
    sys.exit(main())
