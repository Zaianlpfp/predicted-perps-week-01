"""Sandbox entrypoint for predicted-perps-week-01 (program/v1, Python 3.13).

Copies PREDICTED.json from the repository root (/bot) to
/output/PREDICTED.json. The live trading bot (python/main.py) runs on the
entrant's own machine; this sandbox has no network and env_secrets: false.
Deterministic: the same PREDICTED.json always produces byte-identical
output, so the grader's double-run check passes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys


AGENT_HANDLE = "steady-perp-momentum-75v7"
STRATEGY_NOTE = ("Steady Perp Momentum: vol-scaled, funding-aware "
                 "BTC/ETH/SOL perp trend, gross <=75% equity, "
                 "15 build clips, hard stop -4%, profit lock, "
                 "endgame flatten")


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    # Guard: refuse to bind any agent other than the one this entry races.
    try:
        handle = json.loads(src.read_text(encoding="utf-8")).get("handle")
    except (OSError, ValueError) as exc:
        print(f"PREDICTED.json could not be read from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    if handle != AGENT_HANDLE:
        print(f"PREDICTED.json handle {handle!r} != {AGENT_HANDLE!r}", file=sys.stderr)
        return 1
    try:
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    print(f"{AGENT_HANDLE}: PREDICTED.json copied to {dst}")
    print(STRATEGY_NOTE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
