"""
Restaurant-admin adapter of the guided demo engine (/demo on the restaurant bot, @OrdeloRestaurantBot): a practice order.
    . definition.py  validate_demo: the rules for ordelo_surveys/surveys/restaurant-demo-v1.json (pure, no config)
    . builders.py    the ONE place that imports the real order-card and kitchen-receipt models (lazily; offline import shim for --dry-run)
    . render.py      bubbles: real builders' output under a demo banner, every OrderAction turned into a dm1 DemoTap (pure, no config)
    . guard.py       awaiting_order(tuid): is a real order still waiting for Accept or Decline? (t_admin_awaiting_order)
    . router.py      RestaurantAdapter and build_demo_router(): mounted by channels/telegram/rest_admin/router.py before the text fallback
    . Plan: plans/telegram-restaurant-demo-plan.md. Importing the package imports nothing heavy.
"""
