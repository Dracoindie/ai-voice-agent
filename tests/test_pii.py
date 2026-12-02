import logging

from shared.pii import RedactingFilter, Redactor, mask_name, mask_phone, redact


def test_redacts_phone_formats():
    assert redact("my number is 98765 43210") == "my number is [PHONE]"
    assert redact("call +91-9876543210 please") == "call [PHONE] please"
    assert "[PHONE]" in redact("मेरा नंबर ९८७६५४३२१० है")


def test_redacts_spoken_digits():
    out = redact("it is nine eight seven six five four three two one zero")
    assert "nine" not in out and "[PHONE]" in out


def test_keeps_dates_times_and_refs():
    text = "booked on 2026-12-08 at 10:30, reference K7M2Q, fee 500"
    assert redact(text) == text


def test_redacts_email_and_ids():
    assert redact("mail a.b@example.com") == "mail [EMAIL]"
    assert "ABCDE1234F" not in redact("PAN ABCDE1234F")


def test_redactor_learns_values():
    r = Redactor()
    r.add("Rahul Sharma", "9876543210")
    out = r("Hi this is Rahul, Rahul Sharma, 9876543210")
    assert "Rahul" not in out and "Sharma" not in out and "9876543210" not in out


def test_masks():
    assert mask_phone("+91 98765 43210") == "********3210"
    assert mask_name("Rahul Sharma") == "Rahul S."


def test_log_filter_redacts_args():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "patient phone %s", ("9876543210",), None)
    RedactingFilter().filter(record)
    assert record.getMessage() == "patient phone [PHONE]"


def test_installed_redaction_covers_all_loggers(caplog):
    from shared.pii import install_log_redaction

    install_log_redaction()
    with caplog.at_level(logging.INFO):
        logging.getLogger("some.library").info("caller said %s", "my number is 9876543210")
    assert "9876543210" not in caplog.text and "[PHONE]" in caplog.text
