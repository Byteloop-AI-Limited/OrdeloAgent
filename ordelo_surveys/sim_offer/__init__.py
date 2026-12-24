"""Survey-backed simulated rider offers; see docs/telegram-surveys.md ("Simulated offers").

The CLI drives runner.py, while router.py records taps and report.py formats results.
The runner uses t_survey RPCs through ordelo_surveys.storage
(ordelo_datamodels/telegram/t_surveys.sql), plus read-only rider_master and rider thread checks.
Pure definition and rendering helpers are independent of the runner.
"""


def is_sim_offer(data: dict) -> bool:
    return data.get("kind") == "sim_offer"
