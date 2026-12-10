"""
Rider/Telegram surveys: definition rules, storage (RPC wrapper), sender, answer-tap router, keyboard and operator CLI.
    . Run: python -m ordelo_surveys FILE [--dry-run | --send | ...]  (see ordelo_surveys/cli.py)
    . Docs: docs/telegram-surveys.md; SQL: ordelo_datamodels/telegram/t_surveys.sql
    . Importing the package imports nothing heavy: submodules import config/aiogram only when used.
"""
