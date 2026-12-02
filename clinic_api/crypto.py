"""Encryption at rest for patient identifiers.

Names and phone numbers are stored encrypted (Fernet / AES-128-CBC + HMAC).
Phone lookups use a keyed HMAC so the raw number never needs to be stored in
plain text or compared directly."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re

from cryptography.fernet import Fernet, InvalidToken

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


class PhoneError(ValueError):
    pass


def normalize_phone(raw: str) -> str:
    """Normalize to digits. Indian numbers become 10 digits (prefix +91 / 0 dropped)."""
    digits = re.sub(r"\D", "", (raw or "").translate(_DEVANAGARI_DIGITS))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) < 10 or len(digits) > 15:
        raise PhoneError("phone number must have 10 digits")
    return digits


class Vault:
    def __init__(self, secret: str) -> None:
        key = hashlib.sha256(("enc:" + secret).encode()).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(key))
        self._hmac_key = hashlib.sha256(("mac:" + secret).encode()).digest()

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken:
            return ""

    def phone_hash(self, normalized_phone: str) -> str:
        return hmac.new(self._hmac_key, normalized_phone.encode(), hashlib.sha256).hexdigest()
