"""Config flow, reauth and the calendar entity inside a real Home Assistant core."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_RESTORED,
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.carddav_bday_calendar.carddav import (
    AddressBook,
    CardDavAuthError,
    CardDavConnectionError,
)
from custom_components.carddav_bday_calendar.const import CONF_ADDRESSBOOKS, DOMAIN
from custom_components.carddav_bday_calendar.vcard import Birthday

CLIENT = "custom_components.carddav_bday_calendar.carddav.CardDavClient"
BOOK = AddressBook("https://c.example/book/", "Kontakte")
USER_INPUT = {
    CONF_URL: "https://contacts.icloud.com",
    CONF_USERNAME: "user@example.com",
    CONF_PASSWORD: "app-password",
    CONF_VERIFY_SSL: True,
}
BIRTHDAYS = [
    Birthday("1", "Max", 10, 8, None),
    Birthday("2", "Erika", 10, 9, 1990),
    Birthday("3", "Schaltjahr", 2, 29, 1992),
]


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="user@example.com",
        unique_id="user@example.com@contacts.icloud.com",
        data={**USER_INPUT, CONF_ADDRESSBOOKS: [BOOK.url]},
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config.async_set_time_zone("Europe/Berlin")
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.fetch_birthdays", return_value=BIRTHDAYS):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


def _calendar_entity_id(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    """Return the calendar entity ID Home Assistant generated for the entry.

    New installations derive the entity ID from the device name (the account)
    and the translated entity name, while existing installations keep the ID
    stored in the entity registry. Tests therefore look it up instead of
    assuming a fixed ID.
    """
    entity_id = er.async_get(hass).async_get_entity_id(
        "calendar", DOMAIN, entry.entry_id
    )
    assert entity_id is not None
    return entity_id


# --- config flow ---------------------------------------------------------


async def test_flow_single_addressbook_creates_entry(hass: HomeAssistant) -> None:
    with patch(f"{CLIENT}.discover_addressbooks", return_value=[BOOK]), patch(
        f"{CLIENT}.fetch_birthdays", return_value=[]
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "user@example.com"
    assert result["data"][CONF_ADDRESSBOOKS] == [BOOK.url]


async def test_flow_multiple_addressbooks_asks_which(hass: HomeAssistant) -> None:
    other = AddressBook("https://c.example/work/", "Arbeit")
    with patch(f"{CLIENT}.discover_addressbooks", return_value=[BOOK, other]), patch(
        f"{CLIENT}.fetch_birthdays", return_value=[]
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        assert result["step_id"] == "addressbooks"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_ADDRESSBOOKS: [other.url]}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_ADDRESSBOOKS] == [other.url]


async def test_flow_errors_and_recovery(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    for side_effect, expected in (
        (CardDavAuthError("no"), "invalid_auth"),
        (CardDavConnectionError("down"), "cannot_connect"),
        (RuntimeError("bug"), "unknown"),
    ):
        with patch(f"{CLIENT}.discover_addressbooks", side_effect=side_effect):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], USER_INPUT
            )
        assert result["errors"] == {"base": expected}

    with patch(f"{CLIENT}.discover_addressbooks", return_value=[]):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "no_addressbooks"}

    with patch(f"{CLIENT}.discover_addressbooks", return_value=[BOOK]), patch(
        f"{CLIENT}.fetch_birthdays", return_value=[]
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_flow_aborts_for_same_account(hass: HomeAssistant) -> None:
    _entry().add_to_hass(hass)
    with patch(f"{CLIENT}.discover_addressbooks", return_value=[BOOK]):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_flow_aborts_for_same_account_regardless_of_username_case(
    hass: HomeAssistant,
) -> None:
    # The unique_id lowercases the username, so this is still the same account.
    _entry().add_to_hass(hass)
    with patch(f"{CLIENT}.discover_addressbooks", return_value=[BOOK]):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_USERNAME: "User@Example.com"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("url", "error"),
    [
        ("http://contacts.icloud.com", "invalid_url"),
        ("file:///etc/passwd", "invalid_url"),
        ("ftp://contacts.icloud.com", "invalid_url"),
        ("contacts.icloud.com", "invalid_url"),
        ("https://", "invalid_url"),
        ("https://exa mple.com", "invalid_url"),
        ("https://user:secret@contacts.icloud.com", "url_contains_credentials"),
    ],
)
async def test_flow_rejects_unusable_url(
    hass: HomeAssistant, url: str, error: str
) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    with patch(f"{CLIENT}.discover_addressbooks") as discover:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_URL: url}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    discover.assert_not_called()
    hass.config_entries.flow.async_abort(result["flow_id"])


# --- reauth --------------------------------------------------------------


async def test_revoked_password_starts_reauth_and_new_password_is_stored(
    hass: HomeAssistant,
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.fetch_birthdays", side_effect=CardDavAuthError("revoked")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]

    with patch(f"{CLIENT}.discover_addressbooks", return_value=[BOOK]), patch(
        f"{CLIENT}.fetch_birthdays", return_value=BIRTHDAYS
    ):
        result = await hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], {CONF_PASSWORD: "new-password"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.state is ConfigEntryState.LOADED


async def test_server_down_retries_setup(hass: HomeAssistant) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.fetch_birthdays", side_effect=CardDavConnectionError("down")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload_removes_the_calendar_entity(hass: HomeAssistant) -> None:
    entry = _entry()
    await _setup(hass, entry)
    entity_id = _calendar_entity_id(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    # Unloading removes the live entity from the platform, but Home Assistant
    # deliberately keeps the entity registry entry and replaces the state with
    # an unavailable, restored placeholder (Entity.async_remove ->
    # RegistryEntry.write_unavailable_state).
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes[ATTR_RESTORED] is True


async def test_calendar_entity_belongs_to_a_service_device(hass: HomeAssistant) -> None:
    entry = _entry()
    await _setup(hass, entry)

    entity_entry = er.async_get(hass).async_get(_calendar_entity_id(hass, entry))
    assert entity_entry is not None
    assert entity_entry.device_id is not None
    device = dr.async_get(hass).async_get(entity_entry.device_id)
    assert device is not None
    assert device.identifiers == {(DOMAIN, entry.entry_id)}
    assert device.name == entry.title
    assert device.manufacturer == "CardDAV"
    assert device.model == "Birthday Calendar"
    assert device.entry_type is dr.DeviceEntryType.SERVICE

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert dr.async_get(hass).async_get(device.id) is None


async def test_failure_of_one_addressbook_fails_the_whole_refresh(
    hass: HomeAssistant,
) -> None:
    # Current behavior: the coordinator has no partial success, so one broken
    # addressbook makes the whole first refresh (and thus setup) fail.
    other = AddressBook("https://c.example/work/", "Arbeit")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="user@example.com",
        unique_id="two-addressbooks",
        data={**USER_INPUT, CONF_ADDRESSBOOKS: [BOOK.url, other.url]},
    )
    entry.add_to_hass(hass)

    def fetch(url: str) -> list[Birthday]:
        if url == BOOK.url:
            return BIRTHDAYS
        raise CardDavConnectionError("down")

    with patch(f"{CLIENT}.fetch_birthdays", side_effect=fetch):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert (
        er.async_get(hass).async_get_entity_id("calendar", DOMAIN, entry.entry_id)
        is None
    )


async def test_stored_addressbook_url_on_other_host_is_refused(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="user@example.com",
        unique_id="manipulated-addressbook",
        data={**USER_INPUT, CONF_ADDRESSBOOKS: ["https://other.example/book/"]},
    )
    entry.add_to_hass(hass)
    # The real client rejects the stored URL before any request is sent.
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


# --- verify_ssl ----------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "expected"),
    [({}, True), ({CONF_VERIFY_SSL: True}, True), ({CONF_VERIFY_SSL: False}, False)],
)
async def test_setup_defaults_verify_ssl_to_true(
    hass: HomeAssistant, extra: dict[str, object], expected: bool
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="user@example.com",
        unique_id="verify-ssl-entry",
        data={
            CONF_URL: USER_INPUT[CONF_URL],
            CONF_USERNAME: USER_INPUT[CONF_USERNAME],
            CONF_PASSWORD: USER_INPUT[CONF_PASSWORD],
            CONF_ADDRESSBOOKS: [BOOK.url],
            **extra,
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.carddav_bday_calendar.async_get_clientsession"
    ) as get_session, patch(f"{CLIENT}.fetch_birthdays", return_value=[]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert get_session.call_args.kwargs["verify_ssl"] is expected


async def test_reauth_defaults_verify_ssl_to_true_without_key(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="user@example.com",
        unique_id="legacy-without-verify-ssl",
        data={
            CONF_URL: USER_INPUT[CONF_URL],
            CONF_USERNAME: USER_INPUT[CONF_USERNAME],
            CONF_PASSWORD: USER_INPUT[CONF_PASSWORD],
            CONF_ADDRESSBOOKS: [BOOK.url],
        },
    )
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.fetch_birthdays", side_effect=CardDavAuthError("revoked")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]

    with patch(
        "custom_components.carddav_bday_calendar.config_flow.async_get_clientsession"
    ) as get_session, patch(
        f"{CLIENT}.discover_addressbooks", return_value=[BOOK]
    ), patch(f"{CLIENT}.fetch_birthdays", return_value=[]):
        result = await hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], {CONF_PASSWORD: "new-password"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert get_session.call_args.kwargs["verify_ssl"] is True


# --- minimum Home Assistant version --------------------------------------


@pytest.mark.parametrize("version", ["2024.10.9", "2024.4.0", "2023.12.0"])
async def test_setup_refuses_unsupported_home_assistant(
    hass: HomeAssistant, version: str
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(
        "custom_components.carddav_bday_calendar.HA_VERSION", version
    ), patch(f"{CLIENT}.fetch_birthdays") as fetch:
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    fetch.assert_not_called()


@pytest.mark.parametrize(
    "version", ["2024.11.0", "2024.11.0b1", "2025.1.0", "2026.1.0.dev20260101", "dev"]
)
async def test_setup_accepts_supported_home_assistant(
    hass: HomeAssistant, version: str
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(
        "custom_components.carddav_bday_calendar.HA_VERSION", version
    ), patch(f"{CLIENT}.fetch_birthdays", return_value=BIRTHDAYS):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


# --- calendar entity -----------------------------------------------------


async def test_state_on_on_a_birthday_and_next_event_attributes(
    hass: HomeAssistant, freezer
) -> None:
    freezer.move_to("2026-10-08 12:00:00+02:00")
    entry = _entry()
    await _setup(hass, entry)

    state = hass.states.get(_calendar_entity_id(hass, entry))
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["message"] == "🎂 Max"
    assert state.attributes["all_day"] is True


async def test_state_off_between_birthdays_and_shows_next_with_age(
    hass: HomeAssistant, freezer
) -> None:
    freezer.move_to("2026-10-08 12:00:00+02:00")
    entry = _entry()
    # Keep the patch active: moving time forward also triggers the 6-hourly refresh.
    with patch(f"{CLIENT}.fetch_birthdays", return_value=BIRTHDAYS):
        await _setup(hass, entry)
        entity_id = _calendar_entity_id(hass, entry)
        # Two days later Max's and Erika's birthdays are over; the leap-day person is next.
        freezer.move_to("2026-10-10 12:00:00+02:00")
        await async_update_entity(hass, entity_id)
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF
    assert state.attributes["message"] == "🎂 Schaltjahr (35)"  # 1 Mar 2027 is the next one


async def test_get_events_service(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-10-08 12:00:00+02:00")
    entry = _entry()
    await _setup(hass, entry)
    entity_id = _calendar_entity_id(hass, entry)

    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": entity_id,
            "start_date_time": "2026-10-01 00:00:00",
            "end_date_time": "2026-10-31 00:00:00",
        },
        blocking=True,
        return_response=True,
    )
    events = response[entity_id]["events"]
    assert [(e["start"], e["end"], e["summary"]) for e in events] == [
        ("2026-10-08", "2026-10-09", "🎂 Max"),
        ("2026-10-09", "2026-10-10", "🎂 Erika (36)"),
    ]

    # A range ending at 09:00 on the 9th still includes that day's all-day event.
    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": entity_id,
            "start_date_time": "2026-10-09 08:00:00",
            "end_date_time": "2026-10-09 09:00:00",
        },
        blocking=True,
        return_response=True,
    )
    assert [e["summary"] for e in response[entity_id]["events"]] == ["🎂 Erika (36)"]


async def test_leap_day_person_in_march_of_non_leap_year(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-10-08 12:00:00+02:00")
    entry = _entry()
    await _setup(hass, entry)
    entity_id = _calendar_entity_id(hass, entry)
    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": entity_id,
            "start_date_time": "2027-02-01 00:00:00",
            "end_date_time": "2027-04-01 00:00:00",
        },
        blocking=True,
        return_response=True,
    )
    events = response[entity_id]["events"]
    assert [(e["start"], e["summary"]) for e in events] == [("2027-03-01", "🎂 Schaltjahr (35)")]


async def test_extreme_birth_years_and_year_9999_events_keep_entity_working(
    hass: HomeAssistant, freezer
) -> None:
    freezer.move_to("2026-10-08 12:00:00+02:00")
    birthdays = [
        *BIRTHDAYS,
        Birthday("4", "Zukunft", 1, 1, 9999),
        Birthday("5", "FastZukunft", 12, 31, 9998),
    ]
    entry = _entry()
    await hass.config.async_set_time_zone("Europe/Berlin")
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.fetch_birthdays", return_value=birthdays):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_id = _calendar_entity_id(hass, entry)

    # Extreme birth years do not raise in the entity state (next_occurrence -> None).
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["message"] == "🎂 Max"

    # A get_events range ending in year 9999 must not try to build year 10000.
    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": entity_id,
            "start_date_time": "9998-01-01 00:00:00",
            "end_date_time": "9999-12-31 00:00:00",
        },
        blocking=True,
        return_response=True,
    )
    events = response[entity_id]["events"]
    assert [e["start"] for e in events] == [
        "9998-03-01",
        "9998-10-08",
        "9998-10-09",
        "9999-03-01",
        "9999-10-08",
        "9999-10-09",
    ]


# --- additional regression tests ------------------------------------------


async def test_flow_requires_selecting_at_least_one_addressbook(hass: HomeAssistant) -> None:
    other = AddressBook("https://c.example/work/", "Arbeit")
    with patch(f"{CLIENT}.discover_addressbooks", return_value=[BOOK, other]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        assert result["step_id"] == "addressbooks"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_ADDRESSBOOKS: []}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "addressbooks"
    assert result["errors"] == {"base": "no_addressbook_selected"}
    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_reauth_errors_keep_the_flow_open(hass: HomeAssistant) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.fetch_birthdays", side_effect=CardDavAuthError("revoked")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]

    for side_effect, expected in (
        (CardDavAuthError("no"), "invalid_auth"),
        (CardDavConnectionError("down"), "cannot_connect"),
        (RuntimeError("bug"), "unknown"),
    ):
        with patch(f"{CLIENT}.discover_addressbooks", side_effect=side_effect):
            result = await hass.config_entries.flow.async_configure(
                flows[0]["flow_id"], {CONF_PASSWORD: "new-password"}
            )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"
        assert result["errors"] == {"base": expected}

    hass.config_entries.flow.async_abort(flows[0]["flow_id"])


async def test_state_is_off_without_any_birthday(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-10-08 12:00:00+02:00")
    entry = _entry()
    await hass.config.async_set_time_zone("Europe/Berlin")
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.fetch_birthdays", return_value=[]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    state = hass.states.get(_calendar_entity_id(hass, entry))
    assert state is not None
    assert state.state == STATE_OFF
