"""Consistency checks for the manifest and the HACS metadata."""

from __future__ import annotations

import json
from pathlib import Path

from custom_components.carddav_bday_calendar.const import DOMAIN, MIN_HA_VERSION

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "custom_components" / DOMAIN


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_manifest_declares_integration_loggers() -> None:
    manifest = _load_json(INTEGRATION_DIR / "manifest.json")
    assert manifest["domain"] == DOMAIN
    assert manifest["loggers"] == [f"custom_components.{DOMAIN}"]
    assert manifest["iot_class"] == "cloud_polling"
    assert manifest["requirements"] == []


def test_hacs_minimum_home_assistant_matches_runtime_check() -> None:
    hacs = _load_json(ROOT / "hacs.json")
    assert hacs["homeassistant"] == ".".join(str(part) for part in MIN_HA_VERSION)
