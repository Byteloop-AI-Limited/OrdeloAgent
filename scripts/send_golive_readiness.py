"""Run the one-time 6 pm readiness campaign. Fill in RIDER_IDS before sending."""
# %%
import sys
from pathlib import Path

from ordelo_surveys.cli import main

RIDER_IDS: list[str] = [
    "447448440754",
    "447405474657",
    "917025311348",
    "447774050024",
    "447459418289",
    "447599942021",
    "447564073495",
    "447929843965",
    "447756227641",
    "447594896153",
    "447823807404",
    "447765522420",
    "447446933210"
]

CAMPAIGN = Path(__file__).resolve().parents[1] / "ordelo_surveys" / "surveys" / "golive-6pm-readiness.json"

# %%


if __name__ == "__main__":
    raise SystemExit(main([str(CAMPAIGN), *sys.argv[1:]], rider_ids=RIDER_IDS))
