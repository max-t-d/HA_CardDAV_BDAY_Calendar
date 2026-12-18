"""Constants for the CardDAV Birthday Calendar integration."""

from datetime import timedelta

DOMAIN = "carddav_bday_calendar"

CONF_ADDRESSBOOKS = "addressbooks"

DEFAULT_URL = "https://contacts.icloud.com"
# Keep in sync with "homeassistant" in hacs.json (checked by tests/test_manifest.py).
MIN_HA_VERSION = (2024, 11, 0)
SCAN_INTERVAL = timedelta(hours=6)
