# CardDAV Birthday Calendar

Home Assistant custom integration that reads the birthdays of your CardDAV
contacts (iCloud, Radicale, Nextcloud, …) and exposes them as **one calendar
entity** with yearly all-day events. Contacts stay the single source of truth;
nothing has to be maintained twice.

Why this exists: iOS builds its "Birthdays" calendar locally from your
contacts, so it is never served via CalDAV. The birthdays only exist in the
contacts, which are reachable via CardDAV.

Inspired by [nicklutt/ha-carddav-birthdays](https://github.com/nicklutt/ha-carddav-birthdays),
which creates one sensor per contact. This is a separate implementation
that creates a single calendar instead.

## Features

- One `calendar.birthdays` entity; works with the calendar card, the
  `calendar.get_events` action and calendar triggers
- Addressbook discovery: enter the server root (e.g. `https://contacts.icloud.com`),
  a direct addressbook URL also works
- Event titles like `🎂 Erika Mustermann (35)`; no age if the contact has no birth year
- Handles Apple's "birthday without year" placeholder (year 1604 / `X-APPLE-OMIT-YEAR`),
  `--MM-DD`, `YYYYMMDD` and 29 February (shown on 1 March in non-leap years)
- Reauth flow if the password is revoked; German and English UI
- No extra Python dependencies; refresh every 6 hours

## Installation

Home Assistant **2024.11.0 or newer** is required. HACS enforces this via
`hacs.json`; for a manual installation the integration checks the version
during setup and refuses to start on older versions with a clear error in the
log.

### HACS (recommended)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=max-t-d&repository=HA_CardDAV_BDAY_Calendar&category=integration)

Or manually:

1. HACS → ⋮ (top right) → *Custom repositories*
2. Repository: `https://github.com/max-t-d/HA_CardDAV_BDAY_Calendar`, type: *Integration* → *Add*
3. Search for "CardDAV Birthday Calendar" in HACS, *Download*
4. Restart Home Assistant

Updates then show up in HACS like any other integration.

### Manual

Copy `custom_components/carddav_bday_calendar` into your
`config/custom_components/` folder and restart.

Then go to *Settings → Devices & services → Add integration → CardDAV Birthday Calendar*.

### iCloud

- Server URL: `https://contacts.icloud.com`
- Username: your Apple Account email
- Password: an **app-specific password** (create one at account.apple.com →
  Sign-In and Security → App-Specific Passwords). Your normal password does not work.

## Example: notification on the morning of a birthday

```yaml
automation:
  - alias: Birthday reminder
    triggers:
      - trigger: calendar
        event: start
        entity_id: calendar.birthdays
        offset: "9:00:00"   # 09:00, the events start at midnight
    actions:
      - action: notify.notify
        data:
          message: "{{ trigger.calendar_event.summary }}"
```

## Refresh behavior

CardDAV has no push mechanism, so the integration polls:

- once when it is set up (Home Assistant start or reload), then **every 6 hours**
- changes to contacts (new birthday, edited date, deleted contact) therefore show
  up with a delay of up to 6 hours
- which birthday is "next" and the `on`/`off` state are calculated locally and
  roll over at midnight, independent of the polling and of server availability
- if a refresh fails, the previous data is kept and the next attempt follows at
  the next interval; revoked credentials start the reauthentication flow

To refresh immediately, call the `homeassistant.update_entity` action on
`calendar.birthdays` (for example from a dashboard button) or reload the
integration under *Settings → Devices & services*.

The interval is fixed in `custom_components/carddav_bday_calendar/const.py`
(`SCAN_INTERVAL`).

## Notes

- The entity state is `on` on a day with a birthday; its attributes show the
  next birthday.
- Each configured account is registered as a service device in the device
  registry (`manufacturer: CardDAV`, `model: Birthday Calendar`); the
  `calendar.birthdays` entity belongs to it.
- The manifest declares `iot_class: cloud_polling`: the primary use case is
  iCloud over the internet and CardDAV has no push mechanism. Local CardDAV
  servers such as Radicale or Nextcloud are supported the same way; they are
  simply polled every 6 hours as well.
- Only contacts with a parseable `BDAY` appear. If an addressbook is large,
  the first refresh may take a moment.
- Connections require `https://`; plain `http://` URLs are rejected, and
  redirects to non-https URLs are refused.
- Requests only go to the configured host and port. For iCloud the documented
  Apple CardDAV shard hosts `contacts.icloud.com` and
  `pNN-contacts.icloud.com` are also allowed. Redirects or URLs returned by the
  server that point to another host or port are refused before any request, so
  credentials are never sent there. Server-provided URLs to loopback,
  link-local or private IP addresses are rejected unless that exact address is
  the server you configured yourself (for local Radicale/Nextcloud instances).
- *Verify SSL certificate* stays enabled by default and should stay that way.
  Only disable it for a self-signed certificate on a server you control –
  without certificate verification, credentials and contact data can be
  intercepted.

## License

[MIT](LICENSE)

## Troubleshooting

The first fetch runs while the integration is being set up, so the calendar is
filled immediately. If it stays empty:

1. Check *Settings → System → Logs* for `carddav_bday_calendar`. A warning
   `No birthdays found in addressbook …` also tells you how many vCards the
   server returned.
2. For details, enable debug logging (*Settings → Devices & services →
   CardDAV Birthday Calendar → Enable debug logging*), reload the integration
   and look at the `REPORT (…) on …` line: it shows how many vCards arrived, how
   many had a usable birthday, how many had no `BDAY` at all and how many were
   dropped as duplicate UIDs. Unreadable birthday formats are listed in a
   warning with all digits replaced by `9`, so no real dates or names end up in
   the log.
3. Make sure the contacts really have a birthday field and that you are
   looking at a month that contains one (the calendar view only shows the
   visible range).
