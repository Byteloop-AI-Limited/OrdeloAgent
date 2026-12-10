"""
Guided practice delivery for riders (/demo on the rider bot): definition rules, pure renderer, run storage, router.
    . definition.py  validate_demo: pure rules for the demo JSON (no config, no aiogram)
    . render.py      pure bubble builders (the REAL job_offer / job_card_view, plus the demo banner)
    . runs.py        RPC wrapper over t_survey_run_* (ordelo_datamodels/telegram/t_surveys.sql)
    . router.py      /demo, dm1 taps, typed codes
    . Plan: plans/telegram-rider-demo-plan.md. Importing the package imports nothing heavy.
"""
