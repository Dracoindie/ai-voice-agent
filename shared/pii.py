"""PII redaction for logs, transcripts and anything persisted for analytics.

Two layers:
1. Pattern based: phone numbers (incl. digits spoken one by one), emails,
   Aadhaar / card-like long numbers, PAN numbers.
2. Value based: values we *know* are PII for this call (the caller's name and
   number once captured) are registered on a ``Redactor`` instance and scrubbed
   everywhere afterwards, even when spoken in a form the patterns miss.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterable

# ASCII + Devanagari digits
_D = r"[0-9०-९]"

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PAN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
# 12-19 digit runs (Aadhaar, cards) with optional separators
_LONG_ID = re.compile(rf"(?<!{_D})(?:{_D}[ -]?){{11,18}}{_D}(?!{_D})")
# phone numbers: 10-13 digits (Indian mobile, optional +91 / 0 prefix) with
# optional separators. Dates like 2026-12-08 (8 digits) and times are untouched.
_PHONE = re.compile(rf"\+?(?<!{_D})(?:{_D}[ .\-()]{{0,2}}){{9,12}}{_D}(?!{_D})")

_NUMBER_WORDS = (
    "zero|oh|one|two|three|four|five|six|seven|eight|nine|double|triple|"
    "shunya|ek|do|teen|char|chaar|paanch|panch|chhe|che|saat|aath|nau|"
    "शून्य|एक|दो|तीन|चार|पांच|पाँच|छह|छः|सात|आठ|नौ"
)
# a run of 7+ spoken digit words ("nine eight seven six ...")
_SPOKEN_DIGITS = re.compile(
    rf"(?:\b(?:{_NUMBER_WORDS})\b[\s,.-]*){{7,}}", re.IGNORECASE
)

REDACTED_PHONE = "[PHONE]"
REDACTED_EMAIL = "[EMAIL]"
REDACTED_ID = "[ID]"
REDACTED_NAME = "[NAME]"


def redact(text: str, extra_values: Iterable[str] = ()) -> str:
    """Return ``text`` with PII replaced by placeholders."""
    if not text:
        return text
    out = text
    for value in sorted({v for v in extra_values if v and len(v) >= 2}, key=len, reverse=True):
        out = re.sub(re.escape(value), REDACTED_NAME if not any(c.isdigit() for c in value) else REDACTED_PHONE, out, flags=re.IGNORECASE)
    out = _EMAIL.sub(REDACTED_EMAIL, out)
    out = _PAN.sub(REDACTED_ID, out)
    out = _PHONE.sub(REDACTED_PHONE, out)
    out = _LONG_ID.sub(REDACTED_ID, out)
    out = _SPOKEN_DIGITS.sub(REDACTED_PHONE + " ", out)
    return out


def mask_phone(phone: str | None) -> str:
    """'9876543210' -> '******3210'."""
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    if len(digits) <= 4:
        return "*" * len(digits)
    return "*" * (len(digits) - 4) + digits[-4:]


def mask_name(name: str | None) -> str:
    """'Rahul Sharma' -> 'Rahul S.'  (first name kept so staff can greet)."""
    if not name:
        return ""
    parts = name.split()
    if len(parts) == 1:
        return parts[0][0] + "***" if len(parts[0]) > 1 else parts[0]
    return f"{parts[0]} {parts[-1][0]}."


class Redactor:
    """Per-call redactor that also scrubs PII values learned during the call."""

    def __init__(self) -> None:
        self._values: set[str] = set()
        self._lock = threading.Lock()

    def add(self, *values: str | None) -> None:
        with self._lock:
            for v in values:
                if not v:
                    continue
                v = v.strip()
                if len(v) < 2:
                    continue
                self._values.add(v)
                # also scrub the individual name parts ("Rahul", "Sharma")
                if not any(c.isdigit() for c in v):
                    for part in v.split():
                        if len(part) >= 3:
                            self._values.add(part)

    def __call__(self, text: str) -> str:
        with self._lock:
            values = tuple(self._values)
        return redact(text, values)


class RedactingFilter(logging.Filter):
    """Logging filter that redacts the final rendered message of every record."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover - malformed record, let logging handle it
            return True
        record.msg = redact(msg)
        record.args = ()
        return True


_installed = False


def install_log_redaction(configure_basic: bool = False) -> None:
    """Redact every log record at creation time, whatever handler later prints it
    (uvicorn, LiveKit's JSON logs, plain logging). Idempotent."""
    global _installed
    if configure_basic and not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if _installed:
        return
    old_factory = logging.getLogRecordFactory()

    def factory(*args, **kwargs) -> logging.LogRecord:
        record = old_factory(*args, **kwargs)
        RedactingFilter().filter(record)
        return record

    logging.setLogRecordFactory(factory)
    _installed = True
