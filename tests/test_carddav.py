"""CardDAV client against a scripted fake session (iCloud-like flow)."""

from __future__ import annotations

import aiohttp
import pytest

from custom_components.carddav_bday_calendar.carddav import (
    CardDavAuthError,
    CardDavClient,
    CardDavConnectionError,
    CardDavError,
    CardDavHttpError,
    parse_report,
)

ROOT = "https://contacts.icloud.com"
PRINCIPAL = "https://contacts.icloud.com:443/1234/principal/"
HOME = "https://p56-contacts.icloud.com:443/1234/carddavhome/"
BOOK = "https://p56-contacts.icloud.com:443/1234/carddavhome/card/"


def _multistatus(*responses: str) -> bytes:
    body = "".join(responses)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:carddav">'
        f"{body}</d:multistatus>"
    ).encode()


def _response(href: str, props: str, status: str = "HTTP/1.1 200 OK") -> str:
    return (
        f"<d:response><d:href>{href}</d:href><d:propstat>"
        f"<d:prop>{props}</d:prop><d:status>{status}</d:status>"
        "</d:propstat></d:response>"
    )


# iCloud answers with absolute hrefs that carry an explicit port.
PRINCIPAL_RESPONSE = _multistatus(
    _response(
        "/",
        f"<d:current-user-principal><d:href>{PRINCIPAL}</d:href></d:current-user-principal>",
    )
)
HOME_SET_RESPONSE = _multistatus(
    _response(
        "/1234/principal/",
        f"<c:addressbook-home-set><d:href>{HOME}</d:href></c:addressbook-home-set>",
    )
)
HOME_LISTING = _multistatus(
    _response(HOME, "<d:resourcetype><d:collection/></d:resourcetype>"),
    _response(
        "/1234/carddavhome/card/",
        "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>"
        "<d:displayname>Kontakte</d:displayname>",
    ),
)


def _vcard(uid: str, name: str, bday: str | None) -> str:
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{name}"]
    if bday:
        lines.append(f"BDAY:{bday}")
    lines.append("END:VCARD")
    return "\n".join(lines)


def _report(*cards: str) -> bytes:
    return _multistatus(
        *(
            f"<d:response><d:href>/c{i}.vcf</d:href><d:propstat><d:prop>"
            f"<c:address-data><![CDATA[{card}]]></c:address-data>"
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            for i, card in enumerate(cards)
        )
    )


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"", headers: dict | None = None):
        self.status = status
        self._body = body
        self.headers = headers or {}

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """Maps (method, url) to a queue of responses; records every request."""

    def __init__(self, script: dict[tuple[str, str], list]):
        self._script = {key: list(values) for key, values in script.items()}
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        queue = self._script.get((method, url))
        if not queue:
            return FakeResponse(404)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item


def _client(session: FakeSession, url: str = ROOT) -> CardDavClient:
    return CardDavClient(session, url, "user@example.com", "app-password")


async def test_icloud_style_discovery():
    session = FakeSession(
        {
            ("PROPFIND", ROOT): [FakeResponse(207, PRINCIPAL_RESPONSE)],
            ("PROPFIND", PRINCIPAL): [FakeResponse(207, HOME_SET_RESPONSE)],
            ("PROPFIND", HOME): [FakeResponse(207, HOME_LISTING)],
        }
    )
    books = await _client(session).discover_addressbooks()
    assert [(b.url, b.name) for b in books] == [(BOOK, "Kontakte")]
    # Auth is sent explicitly on every hop, including the other host.
    assert all(kwargs["auth"].login == "user@example.com" for _, _, kwargs in session.calls)


async def test_icloud_three_digit_shard_discovery():
    # Real iCloud responses also point to three-digit shards like p128.
    home = "https://p128-contacts.icloud.com:443/1234/carddavhome/"
    book = "https://p128-contacts.icloud.com:443/1234/carddavhome/card/"
    home_set = _multistatus(
        _response(
            "/1234/principal/",
            f"<c:addressbook-home-set><d:href>{home}</d:href></c:addressbook-home-set>",
        )
    )
    listing = _multistatus(
        _response(home, "<d:resourcetype><d:collection/></d:resourcetype>"),
        _response(
            book,
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>"
            "<d:displayname>Kontakte</d:displayname>",
        ),
    )
    session = FakeSession(
        {
            ("PROPFIND", ROOT): [FakeResponse(207, PRINCIPAL_RESPONSE)],
            ("PROPFIND", PRINCIPAL): [FakeResponse(207, home_set)],
            ("PROPFIND", home): [FakeResponse(207, listing)],
        }
    )
    books = await _client(session).discover_addressbooks()
    assert [(b.url, b.name) for b in books] == [(book, "Kontakte")]
    assert [url for _, url, _ in session.calls] == [ROOT, PRINCIPAL, home]


async def test_direct_addressbook_url():
    listing = _multistatus(
        _response(
            "/dav/book/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    url = "https://radicale.example/dav/book/"
    session = FakeSession({("PROPFIND", url): [FakeResponse(207, listing)]})
    books = await _client(session, url).discover_addressbooks()
    assert [(b.url, b.name) for b in books] == [(url, "book")]


async def test_well_known_fallback():
    wk = "https://example.org/.well-known/carddav"
    # The listing must stay on the configured host (example.org), not iCloud.
    listing = HOME_LISTING.replace(b"p56-contacts.icloud.com", b"example.org").replace(
        b"carddavhome/card/", b"x/"
    )
    session = FakeSession(
        {
            ("PROPFIND", "https://example.org"): [FakeResponse(405)],
            ("PROPFIND", wk): [FakeResponse(207, listing)],
        }
    )
    # The well-known response lists an addressbook directly.
    books = await _client(session, "https://example.org").discover_addressbooks()
    assert [(b.url, b.name) for b in books] == [("https://example.org/1234/x/", "Kontakte")]


async def test_redirect_to_other_host_is_refused():
    session = FakeSession(
        {
            ("PROPFIND", ROOT): [FakeResponse(301, headers={"Location": "https://other.example/dav/"})],
            ("PROPFIND", "https://other.example/dav/"): [FakeResponse(207, HOME_LISTING)],
        }
    )
    with pytest.raises(CardDavError, match="not allowed"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_https_to_http_redirect_is_refused():
    session = FakeSession(
        {("PROPFIND", ROOT): [FakeResponse(302, headers={"Location": "http://evil.example/"})]}
    )
    with pytest.raises(CardDavError, match="non-https"):
        await _client(session).discover_addressbooks()
    assert len(session.calls) == 1


async def test_redirect_to_other_scheme_is_refused():
    session = FakeSession(
        {("PROPFIND", ROOT): [FakeResponse(301, headers={"Location": "ftp://evil.example/dav/"})]}
    )
    with pytest.raises(CardDavError, match="non-https"):
        await _client(session).discover_addressbooks()
    assert len(session.calls) == 1


async def test_http_server_url_is_refused_before_any_request():
    session = FakeSession({})
    with pytest.raises(CardDavError, match="non-https"):
        await _client(session, "http://contacts.icloud.com").discover_addressbooks()
    assert session.calls == []


async def test_http_addressbook_url_is_refused_before_any_request():
    session = FakeSession({})
    with pytest.raises(CardDavError, match="non-https"):
        await _client(session).fetch_birthdays("http://contacts.icloud.com/book/")
    assert session.calls == []


async def test_non_https_url_from_server_response_is_refused():
    principal = _multistatus(
        _response(
            "/",
            "<d:current-user-principal><d:href>http://127.0.0.1:8123/</d:href>"
            "</d:current-user-principal>",
        )
    )
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(207, principal)]})
    with pytest.raises(CardDavError, match="non-https"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_non_https_addressbook_href_is_refused():
    listing = _multistatus(
        _response(
            "http://evil.example/dav/book/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(207, listing)]})
    with pytest.raises(CardDavError, match="non-https"):
        await _client(session).discover_addressbooks()
    assert len(session.calls) == 1


async def test_url_with_embedded_credentials_is_refused():
    session = FakeSession({})
    with pytest.raises(CardDavError, match="credentials") as err:
        await _client(session, "https://user:secret@contacts.icloud.com").discover_addressbooks()
    assert "secret" not in str(err.value)
    assert session.calls == []


async def test_credentials_are_never_sent_to_non_approved_hosts():
    foreign = "https://other.example/principal/"
    principal = _multistatus(
        _response(
            "/",
            f"<d:current-user-principal><d:href>{foreign}</d:href></d:current-user-principal>",
        )
    )
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(207, principal)]})
    with pytest.raises(CardDavError, match="not allowed"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]
    assert all(
        kwargs["auth"].login == "user@example.com" for _, _, kwargs in session.calls
    )


async def test_protocol_relative_redirect_to_other_host_is_refused():
    session = FakeSession(
        {("PROPFIND", ROOT): [FakeResponse(302, headers={"Location": "//other.example/dav/"})]}
    )
    with pytest.raises(CardDavError, match="not allowed"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_redirect_to_other_port_is_refused():
    session = FakeSession(
        {
            ("PROPFIND", ROOT): [
                FakeResponse(
                    301,
                    headers={"Location": "https://contacts.icloud.com:8443/dav/"},
                )
            ]
        }
    )
    with pytest.raises(CardDavError, match="port"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_relative_redirect_on_same_host_is_followed():
    url = "https://radicale.example/dav/book/"
    target = "https://radicale.example/redirected/"
    listing = _multistatus(
        _response(
            "/redirected/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession(
        {
            ("PROPFIND", url): [FakeResponse(302, headers={"Location": "/redirected/"})],
            ("PROPFIND", target): [FakeResponse(207, listing)],
        }
    )
    books = await _client(session, url).discover_addressbooks()
    assert [b.url for b in books] == [target]


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_redirect_without_location_is_refused(status: int):
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(status)]})
    with pytest.raises(CardDavError, match="Location"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


@pytest.mark.parametrize("status", [303, 305])
async def test_303_and_305_redirects_are_not_followed(status: int):
    session = FakeSession(
        {
            ("PROPFIND", ROOT): [
                FakeResponse(
                    status, headers={"Location": "https://contacts.icloud.com/other/"}
                )
            ],
            ("PROPFIND", "https://contacts.icloud.com/other/"): [
                FakeResponse(207, HOME_LISTING)
            ],
        }
    )
    with pytest.raises(CardDavError, match="Refusing to follow"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_redirect_loop_on_same_host_hits_the_redirect_limit():
    url = "https://radicale.example/dav/"
    session = FakeSession(
        {("PROPFIND", url): [FakeResponse(302, headers={"Location": "/dav/"})]}
    )
    with pytest.raises(CardDavError, match="Too many redirects"):
        await _client(session, url).discover_addressbooks()
    # _MAX_REDIRECTS = 5 redirects are followed, so 6 requests are sent in total.
    assert [u for _, u, _ in session.calls] == [url] * 6


@pytest.mark.parametrize(
    "target",
    [
        "https://127.0.0.1/dav/",
        "https://127.0.0.1:8123/dav/",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/dav/",
        "https://172.16.0.1/dav/",
        "https://192.168.1.20/dav/",
        "https://[::1]/dav/",
        "https://localhost/dav/",
    ],
)
async def test_server_supplied_private_target_is_refused(target: str):
    principal = _multistatus(
        _response(
            "/",
            f"<d:current-user-principal><d:href>{target}</d:href></d:current-user-principal>",
        )
    )
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(207, principal)]})
    with pytest.raises(CardDavError, match="private|loopback"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_addressbook_href_to_private_address_is_refused():
    listing = _multistatus(
        _response(
            "https://127.0.0.1/book/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(207, listing)]})
    with pytest.raises(CardDavError, match="private|loopback"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_redirect_to_private_address_is_refused():
    session = FakeSession(
        {
            ("PROPFIND", ROOT): [
                FakeResponse(302, headers={"Location": "https://169.254.169.254/"})
            ]
        }
    )
    with pytest.raises(CardDavError, match="private|loopback"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_addressbook_href_on_other_port_is_refused():
    listing = _multistatus(
        _response(
            "https://p56-contacts.icloud.com:8443/1234/carddavhome/card/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(207, listing)]})
    with pytest.raises(CardDavError, match="port"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.contacts.icloud.com/dav/",
        "https://p56-contacts.icloud.com.evil.example/dav/",
        "https://p-contacts.icloud.com/dav/",
        "https://q56-contacts.icloud.com/dav/",
        "https://p12345-contacts.icloud.com/dav/",
    ],
)
async def test_icloud_allowlist_is_narrow(target: str):
    principal = _multistatus(
        _response(
            "/",
            f"<d:current-user-principal><d:href>{target}</d:href></d:current-user-principal>",
        )
    )
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(207, principal)]})
    with pytest.raises(CardDavError, match="not allowed"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_icloud_host_is_not_allowed_for_other_servers():
    url = "https://radicale.example/dav/book/"
    listing = _multistatus(
        _response(
            "https://p56-contacts.icloud.com/1234/carddavhome/card/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession({("PROPFIND", url): [FakeResponse(207, listing)]})
    with pytest.raises(CardDavError, match="not allowed"):
        await _client(session, url).discover_addressbooks()
    assert [u for _, u, _ in session.calls] == [url]


async def test_host_comparison_is_normalized_for_idna_case_and_trailing_dot():
    configured = "https://Bücher.Example./dav/book/"
    href = "https://xn--bcher-kva.example/dav/book/"
    listing = _multistatus(
        _response(
            href,
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession({("PROPFIND", configured): [FakeResponse(207, listing)]})
    books = await _client(session, configured).discover_addressbooks()
    assert [b.url for b in books] == [href]


async def test_configured_private_host_is_allowed():
    url = "https://192.168.1.10/dav/book/"
    listing = _multistatus(
        _response(
            "/dav/book/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession({("PROPFIND", url): [FakeResponse(207, listing)]})
    books = await _client(session, url).discover_addressbooks()
    assert [(b.url, b.name) for b in books] == [(url, "book")]


async def test_server_href_to_other_private_host_is_refused_for_local_server():
    url = "https://192.168.1.10/dav/book/"
    listing = _multistatus(
        _response(
            "https://192.168.1.11/dav/book/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession({("PROPFIND", url): [FakeResponse(207, listing)]})
    with pytest.raises(CardDavError, match="private|loopback"):
        await _client(session, url).discover_addressbooks()
    assert [u for _, u, _ in session.calls] == [url]


async def test_stored_addressbook_url_on_other_host_is_refused():
    session = FakeSession({})
    with pytest.raises(CardDavError, match="not allowed"):
        await _client(session).fetch_birthdays("https://other.example/book/")
    assert session.calls == []


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/book/",
        "https://169.254.169.254/book/",
        "https://10.1.2.3/book/",
    ],
)
async def test_stored_addressbook_url_to_private_address_is_refused(url: str):
    session = FakeSession({})
    with pytest.raises(CardDavError, match="private|loopback"):
        await _client(session).fetch_birthdays(url)
    assert session.calls == []



async def test_401_is_auth_error():
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(401)]})
    with pytest.raises(CardDavAuthError):
        await _client(session).discover_addressbooks()


async def test_network_error_is_connection_error():
    session = FakeSession({("PROPFIND", ROOT): [aiohttp.ClientConnectionError("boom")]})
    with pytest.raises(CardDavConnectionError):
        await _client(session).discover_addressbooks()


async def test_unreachable_dav_raises_http_error():
    session = FakeSession({})  # everything 404
    with pytest.raises(CardDavHttpError):
        await _client(session).discover_addressbooks()


async def test_fetch_birthdays_falls_back_to_unfiltered_query():
    report = _report(
        _vcard("1", "Erika", "1990-05-17"),
        _vcard("2", "No Birthday", None),
        _vcard("3", "Max", "--0101"),
        _vcard("1", "Erika (duplicate)", "1990-05-17"),
    )
    session = FakeSession({("REPORT", BOOK): [FakeResponse(400), FakeResponse(207, report)]})
    birthdays = await _client(session).fetch_birthdays(BOOK)

    assert [(b.uid, b.name) for b in birthdays] == [("1", "Erika"), ("3", "Max")]
    assert len(session.calls) == 2
    assert b"prop-filter" in session.calls[0][2]["data"]
    assert b"prop-filter" not in session.calls[1][2]["data"]


async def test_fetch_birthdays_raises_when_both_queries_fail():
    session = FakeSession({("REPORT", BOOK): [FakeResponse(501)]})
    with pytest.raises(CardDavHttpError) as err:
        await _client(session).fetch_birthdays(BOOK)
    assert err.value.status == 501


async def test_fetch_birthdays_falls_back_when_filtered_query_returns_nothing():
    # Server answers 207 but ignores partial retrieval: no address-data at all.
    empty = _multistatus(
        "<d:response><d:href>/c0.vcf</d:href><d:propstat><d:prop/>"
        "<d:status>HTTP/1.1 404 Not Found</d:status></d:propstat></d:response>"
    )
    full = _report(_vcard("1", "Erika", "1990-05-17"))
    session = FakeSession({("REPORT", BOOK): [FakeResponse(207, empty), FakeResponse(207, full)]})
    birthdays = await _client(session).fetch_birthdays(BOOK)
    assert [b.name for b in birthdays] == ["Erika"]
    assert len(session.calls) == 2


async def test_fetch_birthdays_without_any_birthday_is_empty_not_an_error(caplog):
    report = _report(_vcard("1", "No Birthday", None))
    session = FakeSession({("REPORT", BOOK): [FakeResponse(207, report)]})
    assert await _client(session).fetch_birthdays(BOOK) == []
    # Both the filtered query and the unfiltered fallback are sent.
    assert len(session.calls) == 2
    assert b"prop-filter" in session.calls[0][2]["data"]
    assert b"prop-filter" not in session.calls[1][2]["data"]
    assert "No birthdays found" in caplog.text
    assert "1 vCards seen" in caplog.text


def test_parse_report_stats_explain_where_contacts_went():
    report = _report(
        _vcard("1", "Erika", "1990-05-17"),
        _vcard("2", "Same UID", "1991-06-18").replace("UID:2", "UID:1"),
        _vcard("3", "No Birthday", None),
        _vcard("4", "Weird", "circa 1980-07-19"),
        _vcard("5", "Weird 2", "circa 1981-08-20"),
    )
    birthdays, stats = parse_report(report)
    assert [b.name for b in birthdays] == ["Erika"]
    assert stats.cards == 5
    assert stats.duplicates == 1
    assert stats.without_bday == 1
    # Digits are masked so that no real dates end up in logs.
    assert dict(stats.unparsed) == {"BDAY:circa 9999-99-99": 2}


async def test_unreadable_bday_formats_are_warned_about(caplog):
    report = _report(_vcard("1", "Erika", "1990-05-17"), _vcard("2", "Weird", "um 1980"))
    session = FakeSession({("REPORT", BOOK): [FakeResponse(207, report)]})
    assert len(await _client(session).fetch_birthdays(BOOK)) == 1
    assert "could not be read" in caplog.text
    assert "BDAY:um 9999" in caplog.text
    assert "Weird" not in caplog.text


def test_parse_report_rejects_garbage():
    with pytest.raises(CardDavError, match="Invalid XML"):
        parse_report(b"<not xml")


@pytest.mark.parametrize("status", [307, 308])
async def test_307_and_308_redirects_are_followed(status: int):
    url = "https://radicale.example/dav/book/"
    target = "https://radicale.example/redirected/"
    listing = _multistatus(
        _response(
            "/redirected/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession(
        {
            ("PROPFIND", url): [FakeResponse(status, headers={"Location": "/redirected/"})],
            ("PROPFIND", target): [FakeResponse(207, listing)],
        }
    )
    books = await _client(session, url).discover_addressbooks()
    assert [(b.url, b.name) for b in books] == [(target, "redirected")]


async def test_protocol_relative_redirect_on_the_same_host_is_followed():
    target = "https://contacts.icloud.com/redirected/"
    listing = _multistatus(
        _response(
            "/redirected/",
            "<d:resourcetype><d:collection/><c:addressbook/></d:resourcetype>",
        )
    )
    session = FakeSession(
        {
            ("PROPFIND", ROOT): [
                FakeResponse(302, headers={"Location": "//contacts.icloud.com/redirected/"})
            ],
            ("PROPFIND", target): [FakeResponse(207, listing)],
        }
    )
    books = await _client(session).discover_addressbooks()
    assert [b.url for b in books] == [target]


@pytest.mark.parametrize(
    "target",
    [
        "https://[::ffff:127.0.0.1]/dav/",
        "https://[::ffff:169.254.169.254]/dav/",
        "https://0.0.0.0/dav/",
    ],
)
async def test_server_supplied_mapped_or_unspecified_target_is_refused(target: str):
    principal = _multistatus(
        _response(
            "/",
            f"<d:current-user-principal><d:href>{target}</d:href></d:current-user-principal>",
        )
    )
    session = FakeSession({("PROPFIND", ROOT): [FakeResponse(207, principal)]})
    with pytest.raises(CardDavError, match="private|loopback"):
        await _client(session).discover_addressbooks()
    assert [url for _, url, _ in session.calls] == [ROOT]


async def test_discovery_without_addressbook_or_home_set_is_empty():
    empty = _multistatus()
    session = FakeSession(
        {
            ("PROPFIND", ROOT): [FakeResponse(207, empty)],
            ("PROPFIND", f"{ROOT}/.well-known/carddav"): [FakeResponse(207, empty)],
        }
    )
    assert await _client(session).discover_addressbooks() == []


async def test_discover_reports_the_configured_url_error_first():
    session = FakeSession({})  # every request answers 404
    with pytest.raises(CardDavHttpError) as err:
        await _client(session).discover_addressbooks()
    assert str(err.value) == f"HTTP 404 from {ROOT}"


@pytest.mark.parametrize(
    ("url", "match"),
    [
        ("https://contacts.icloud.com:99999/dav/", "invalid port"),
        ("https://[::1", "malformed URL"),
        (f"https://{'a' * 64}.example/dav/", "invalid host name"),
    ],
)
async def test_malformed_server_url_is_refused(url: str, match: str):
    session = FakeSession({})
    with pytest.raises(CardDavError, match=match):
        _client(session, url)
    assert session.calls == []
