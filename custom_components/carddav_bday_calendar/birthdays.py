"""Date logic for birthdays. Pure Python, no Home Assistant imports."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

from .vcard import Birthday

_MIN_YEAR = 1
_MAX_YEAR = 9999  # datetime.date supports years 1..9999 only


def _is_leap(year: int) -> bool:
    # Not stdlib "calendar": this package has its own calendar.py platform module.
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def occurrence_in_year(birthday: Birthday, year: int) -> date | None:
    """Date of the birthday in the given year (29 Feb falls on 1 Mar in non-leap years).

    Returns None for years outside the representable range 1..9999.
    """
    if not _MIN_YEAR <= year <= _MAX_YEAR:
        return None
    if birthday.month == 2 and birthday.day == 29 and not _is_leap(year):
        return date(year, 3, 1)
    return date(year, birthday.month, birthday.day)


def next_occurrence(birthday: Birthday, today: date) -> date | None:
    """First birthday on or after ``today`` (the birth date itself does not count).

    O(1): only the current year and the following year are candidates. Returns
    None if no occurrence can be represented, e.g. when today is in 9999 and
    this year's birthday has already passed (the next year would be 10000).
    """
    for year in (today.year, today.year + 1):
        if year > _MAX_YEAR:
            break
        if birthday.year is not None and year <= birthday.year:
            continue
        occurrence = occurrence_in_year(birthday, year)
        if occurrence is not None and occurrence >= today:
            return occurrence
    return None


def occurrences_between(birthday: Birthday, start: date, end: date) -> Iterator[date]:
    """Birthdays with ``start <= date < end`` (years capped at 9999)."""
    first_year = start.year
    if birthday.year is not None:
        first_year = max(first_year, birthday.year + 1)
    last_year = min(end.year, _MAX_YEAR)
    for year in range(first_year, last_year + 1):
        occurrence = occurrence_in_year(birthday, year)
        if occurrence is not None and start <= occurrence < end:
            yield occurrence


def event_title(birthday: Birthday, occurrence: date) -> str:
    """Calendar title, e.g. "🎂 Erika Mustermann (35)"; no age without a birth year."""
    if birthday.year is None:
        return f"🎂 {birthday.name}"
    return f"🎂 {birthday.name} ({occurrence.year - birthday.year})"
