"""Shared constants for the demo tests: the shipped definition, its sha and the usual identities."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

DEMO_PATH = Path(__file__).resolve().parents[3] / "ordelo_surveys" / "surveys" / "rider-demo-v1.json"
DEFN = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
SHA = hashlib.sha256(DEMO_PATH.read_bytes()).hexdigest()
