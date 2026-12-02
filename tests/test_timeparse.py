from datetime import date, time

import pytest

from clinic_api.timeparse import ParseError, parse_date, parse_time, spoken_date, spoken_time

TODAY = date(2026, 12, 2)  # Wednesday


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2026-12-08", date(2026, 12, 8)),
        ("today", TODAY),
        ("tomorrow", date(2026, 12, 3)),
        ("kal", date(2026, 12, 3)),
        ("parso", date(2026, 12, 4)),
        ("friday", date(2026, 12, 4)),
        ("next wednesday", date(2026, 12, 9)),
        ("wednesday", TODAY),
        ("9 december", date(2026, 12, 9)),
        ("December 9th", date(2026, 12, 9)),
        ("5 jan", date(2027, 1, 5)),
        ("10/12", date(2026, 12, 10)),
        ("शुक्रवार", date(2026, 12, 4)),
    ],
)
def test_parse_date(value, expected):
    assert parse_date(value, TODAY) == expected


def test_parse_date_rejects_garbage():
    with pytest.raises(ParseError):
        parse_date("whenever", TODAY)


@pytest.mark.parametrize(
    "value,expected",
    [("10:30", time(10, 30)), ("10:30 AM", time(10, 30)), ("5 pm", time(17)), ("5", time(17)),
     ("17:00", time(17)), ("12 pm", time(12)), ("9.45 a.m.", time(9, 45)), ("1130", time(11, 30))],
)
def test_parse_time(value, expected):
    assert parse_time(value) == expected


def test_spoken_forms():
    assert spoken_time("09:00") == "9 AM"
    assert spoken_time("13:20") == "1:20 PM"
    assert spoken_date("2026-12-03", TODAY) == "tomorrow, Thursday, 3 December"
