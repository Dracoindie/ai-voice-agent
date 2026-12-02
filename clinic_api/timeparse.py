"""Forgiving date/time parsing. The LLM is asked for ISO values, but callers say
things like "tomorrow" or "5 pm" and models occasionally pass them through, so the
API accepts those too instead of failing the turn."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

_WEEKDAYS = {
    "monday": 0, "mon": 0, "somvar": 0, "सोमवार": 0,
    "tuesday": 1, "tue": 1, "tues": 1, "mangalvar": 1, "मंगलवार": 1,
    "wednesday": 2, "wed": 2, "budhvar": 2, "बुधवार": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "guruvar": 3, "गुरुवार": 3,
    "friday": 4, "fri": 4, "shukravar": 4, "शुक्रवार": 4,
    "saturday": 5, "sat": 5, "shanivar": 5, "शनिवार": 5,
    "sunday": 6, "sun": 6, "ravivar": 6, "रविवार": 6,
}
_RELATIVE = {
    "today": 0, "aaj": 0, "आज": 0,
    "tomorrow": 1, "kal": 1, "कल": 1,
    "day after tomorrow": 2, "parso": 2, "परसों": 2,
}
_MONTHS = {
    m: i + 1
    for i, names in enumerate(
        [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
         ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
         ("oct", "october"), ("nov", "november"), ("dec", "december")]
    )
    for m in names
}


class ParseError(ValueError):
    pass


def parse_date(value: str, today: date) -> date:
    s = (value or "").strip().lower().rstrip(".")
    if not s:
        raise ParseError("date is required")
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        pass
    if s in _RELATIVE:
        return today + timedelta(days=_RELATIVE[s])
    s2 = s.removeprefix("next ").removeprefix("this ").strip()
    if s2 in _WEEKDAYS:
        delta = (_WEEKDAYS[s2] - today.weekday()) % 7
        if delta == 0 and s.startswith("next "):
            delta = 7
        return today + timedelta(days=delta)
    # "9 december", "december 9", "9 dec 2026", "9/12", "09-12-2026" (day first, Indian style)
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)(?:,?\s+(\d{4}))?", s) or None
    if m and m.group(2) in _MONTHS:
        return _with_year(int(m.group(1)), _MONTHS[m.group(2)], m.group(3), today)
    m = re.fullmatch(r"([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", s)
    if m and m.group(1) in _MONTHS:
        return _with_year(int(m.group(2)), _MONTHS[m.group(1)], m.group(3), today)
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?", s)
    if m:
        year = m.group(3)
        if year and len(year) == 2:
            year = "20" + year
        return _with_year(int(m.group(1)), int(m.group(2)), year, today)
    raise ParseError(f"could not understand the date '{value}', use YYYY-MM-DD")


def _with_year(day: int, month: int, year: str | None, today: date) -> date:
    try:
        if year:
            return date(int(year), month, day)
        d = date(today.year, month, day)
        if d < today - timedelta(days=1):
            d = date(today.year + 1, month, day)
        return d
    except ValueError as e:
        raise ParseError(str(e)) from e


def parse_time(value: str) -> time:
    s = (value or "").strip().lower().replace(".", "")
    s = re.sub(r"\s+", " ", s)
    m = re.fullmatch(r"(\d{1,2})(?::?(\d{2}))?\s*(am|pm|a m|p m)?", s)
    if not m:
        if s in {"noon", "midday"}:
            return time(12, 0)
        raise ParseError(f"could not understand the time '{value}', use HH:MM")
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").replace(" ", "")
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    elif not ampm and 1 <= hour <= 7:
        # clinic hours: "at 5" means 5 PM, nobody books a 5 AM consultation
        hour += 12
    if hour > 23 or minute > 59:
        raise ParseError(f"invalid time '{value}'")
    return time(hour, minute)


def spoken_time(t: str | time) -> str:
    if isinstance(t, str):
        t = time.fromisoformat(t)
    h = t.hour % 12 or 12
    suffix = "AM" if t.hour < 12 else "PM"
    return f"{h}:{t.minute:02d} {suffix}" if t.minute else f"{h} {suffix}"


def spoken_date(d: str | date, today: date | None = None) -> str:
    if isinstance(d, str):
        d = date.fromisoformat(d)
    base = d.strftime("%A, ") + f"{d.day} " + d.strftime("%B")
    if today is not None:
        if d == today:
            return "today, " + base
        if d == today + timedelta(days=1):
            return "tomorrow, " + base
    return base


def time_of_day_matches(t: str, part: str | None) -> bool:
    if not part:
        return True
    hour = int(t[:2])
    part = part.lower()
    if part.startswith("morn") or part in {"subah", "सुबह"}:
        return hour < 12
    if part.startswith("after") or part in {"dopahar", "दोपहर"}:
        return 12 <= hour < 16
    if part.startswith("even") or part in {"shaam", "sham", "शाम"}:
        return hour >= 16
    return True


def to_datetime(d: date, t: time, tz) -> datetime:
    return datetime.combine(d, t, tzinfo=tz)
