"""CardDAV Birthday Calendar: contact birthdays as one Home Assistant calendar."""

from __future__ import annotations

import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .carddav import CardDavClient
from .const import CONF_ADDRESSBOOKS, MIN_HA_VERSION
from .coordinator import BirthdayCoordinator

PLATFORMS: list[Platform] = [Platform.CALENDAR]

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")

type CardDavConfigEntry = ConfigEntry[BirthdayCoordinator]


def _ha_version_supported(version: str) -> bool:
    """Return True if the running Home Assistant meets MIN_HA_VERSION."""
    match = _VERSION_RE.match(version)
    if match is None:
        # Unknown version scheme: do not block the setup.
        return True
    return tuple(int(part) for part in match.groups()) >= MIN_HA_VERSION


async def async_setup_entry(hass: HomeAssistant, entry: CardDavConfigEntry) -> bool:
    """Set up the integration from a config entry."""
    if not _ha_version_supported(HA_VERSION):
        raise ConfigEntryError(
            "CardDAV Birthday Calendar requires Home Assistant "
            f"{'.'.join(str(part) for part in MIN_HA_VERSION)} or newer "
            f"(running {HA_VERSION})"
        )
    session = async_get_clientsession(
        hass, verify_ssl=entry.data.get(CONF_VERIFY_SSL, True)
    )
    client = CardDavClient(
        session,
        entry.data[CONF_URL],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    coordinator = BirthdayCoordinator(
        hass, entry, client, entry.data[CONF_ADDRESSBOOKS]
    )
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CardDavConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
