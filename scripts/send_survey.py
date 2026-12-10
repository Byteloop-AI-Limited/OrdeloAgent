"""Compatibility shim: the survey CLI now lives in ordelo_surveys/cli.py (run it as python -m ordelo_surveys)."""

from ordelo_surveys.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
