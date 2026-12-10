"""
Guided practice demos (/demo): one shared engine, one adapter per bot. Importing the package imports nothing heavy.
    . engine.py      the Demo run lifecycle (/demo, taps, compare-and-set before send, Replay, recap question); owns no step graph, no timers
    . common.py      pure shared pieces: Bubble, DIVIDER, fill, definition checks, SURVEYS_DIR (the folder of the shipped JSON)
    . runs.py        RPC wrapper over t_survey_run_* (ordelo_datamodels/telegram/t_surveys.sql)
    . registry.py    bot_key -> adapter package, used by the operator CLI (ordelo_surveys/cli.py)
    . rider/         the rider adapter: definition.py (rules), render.py (bubbles), router.py (story, typed codes, timer)
    . restaurant/    the restaurant-admin adapter: definition.py, builders.py (the one lazy import of the real card/receipt models), render.py, guard.py, router.py
    . Plans: plans/telegram-rider-demo-plan.md, plans/telegram-restaurant-demo-plan.md
"""
