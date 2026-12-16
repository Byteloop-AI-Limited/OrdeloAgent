"""Run the one-time 6 pm readiness campaign. Fill in RIDER_IDS before sending."""

import sys
from pathlib import Path

from ordelo_surveys.cli import main

RIDER_IDS: list[str] = []
CAMPAIGN = Path(__file__).resolve().parents[1] / "ordelo_surveys" / "surveys" / "golive-6pm-readiness.json"


if __name__ == "__main__":
    raise SystemExit(main([str(CAMPAIGN), *sys.argv[1:]], rider_ids=RIDER_IDS))
