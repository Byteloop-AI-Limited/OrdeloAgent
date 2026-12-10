"""Shared constants for the demo tests: the shipped definition, its sha and the usual identities."""

from __future__ import annotations

import hashlib
import json
from ordelo_surveys.demo.common import SURVEYS_DIR

DEMO_PATH = SURVEYS_DIR / "rider-demo-v1.json"
DEFN = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
SHA = hashlib.sha256(DEMO_PATH.read_bytes()).hexdigest()
