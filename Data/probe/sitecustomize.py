"""Attach instrumentation only to the official Expert evaluator subprocess."""

import os
from pathlib import Path
import sys


if os.environ.get("EVO_EXPERT_EVENTS") and any(
    Path(arg).name == "leaderboard_evaluator_local.py" for arg in sys.orig_argv[1:2]
):
    try:
        from expert_events import install

        install(Path(os.environ["EVO_EXPERT_EVENTS"]))
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)
