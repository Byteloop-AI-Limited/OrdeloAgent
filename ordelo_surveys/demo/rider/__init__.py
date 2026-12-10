"""
Rider adapter of the guided demo engine (/demo on the rider bot). Importing the package imports nothing heavy.
    . definition.py  validate_demo: pure rules for rider-demo-v1.json (no config, no aiogram session, no database)
    . render.py      pure bubble builders (the REAL job_offer / job_card_view, plus the demo banner)
    . router.py      RiderAdapter + build_demo_router(): the rider's story, typed codes and auto-advance timer on engine.build_router
"""
