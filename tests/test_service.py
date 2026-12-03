import sqlite3
import threading
from datetime import timedelta

import pytest

from clinic_api.service import ClinicError


def book(service, **kw):
    args = dict(doctor_id="dr-ananya-rao", date_str="2026-12-03", time_str="10:00",
                patient_name="Rahul Sharma", phone="9876543210", reason="fever")
    args.update(kw)
    return service.book(**args)


def test_doctor_matching_by_name_specialty_alias_and_hindi(service):
    assert [d["id"] for d in service.match_doctors("dermatologist")] == ["dr-arjun-singh"]
    assert [d["id"] for d in service.match_doctors("skin")] == ["dr-arjun-singh"]
    assert [d["id"] for d in service.match_doctors("Dr. Mehta")] == ["dr-vikram-mehta"]
    assert [d["id"] for d in service.match_doctors("Metha")] == ["dr-vikram-mehta"]  # STT misspelling
    assert [d["id"] for d in service.match_doctors("बच्चों का डॉक्टर")] == ["dr-priya-nair"]
    assert len(service.match_doctors(None)) == 7


def test_availability_skips_past_slots_today(service, clock):
    # 9:00 now + 30 min lead time: the first bookable slot today is 9:30
    res = service.availability("dr-ananya-rao", "2026-12-02")
    first = res["results"][0]
    assert first["date"] == "2026-12-02"
    assert first["slots"][0] == "09:30"


def test_availability_moves_to_next_open_day(service):
    # Dr. Arjun Singh works Tue/Thu/Sat. A Wednesday request returns Thursday.
    res = service.availability("skin", "2026-12-02")
    assert res["results"][0]["date"] == "2026-12-03"
    assert "Nothing free" in res["note"]


def test_availability_respects_leave_and_sunday(service):
    res = service.availability("dr-arjun-singh", "2026-12-12")  # on leave that Saturday
    assert res["results"][0]["date"] == "2026-12-15"
    res = service.availability("dr-ananya-rao", "2026-12-06")  # Sunday
    assert res["results"][0]["date"] == "2026-12-07"


def test_time_of_day_filter(service):
    res = service.availability("dr-ananya-rao", "2026-12-07", time_of_day="evening")
    assert all(s >= "16:00" for s in res["results"][0]["slots"])


def test_book_and_slot_disappears(service):
    appt = book(service)
    assert appt["status"] == "booked" and len(appt["ref"]) == 5
    assert appt["patient"] == "Rahul S." and appt["phone"].endswith("3210")
    slots = service.free_slots("dr-ananya-rao", service.today() + timedelta(days=1))
    assert "10:00" not in slots


def test_double_booking_is_refused_with_alternatives(service):
    book(service)
    with pytest.raises(ClinicError) as e:
        book(service, patient_name="Meera Joshi", phone="9123456780")
    assert e.value.code == "slot_taken"
    alts = e.value.data["alternatives"]
    assert alts and {"date", "time", "spoken"} <= set(alts[0])
    assert alts[0]["time"] in {"09:45", "10:15"}  # nearest free times


def test_same_patient_same_doctor_same_day_refused(service):
    book(service)
    with pytest.raises(ClinicError) as e:
        book(service, time_str="11:00")
    assert e.value.code == "already_booked"


def test_invalid_inputs(service):
    with pytest.raises(ClinicError) as e:
        book(service, phone="12345")
    assert e.value.code == "invalid_phone"
    with pytest.raises(ClinicError) as e:
        book(service, time_str="10:07")
    assert e.value.code == "not_a_slot"
    with pytest.raises(ClinicError) as e:
        book(service, date_str="2026-12-01")
    assert e.value.code == "date_in_past"
    with pytest.raises(ClinicError) as e:
        book(service, date_str="2026-12-25")
    assert e.value.code == "clinic_closed"
    with pytest.raises(ClinicError) as e:
        book(service, doctor_id="dr-vikram-mehta", date_str="2026-12-03")  # Thursday, not his day
    assert e.value.code == "doctor_unavailable"


def test_accepts_natural_date_time(service):
    appt = book(service, date_str="tomorrow", time_str="10:30 am")
    assert (appt["date"], appt["time"]) == ("2026-12-03", "10:30")


def test_find_reschedule_cancel(service):
    appt = book(service)
    found = service.find_appointments("+91 98765 43210")
    assert [a["ref"] for a in found] == [appt["ref"]]

    moved = service.reschedule(appt["ref"], "9876543210", "2026-12-04", "11:00")
    assert (moved["date"], moved["time"], moved["reschedule_count"]) == ("2026-12-04", "11:00", 1)
    assert "10:00" in service.free_slots("dr-ananya-rao", service.today() + timedelta(days=1))

    cancelled = service.cancel(appt["ref"], "9876543210", "feeling better")
    assert cancelled["status"] == "cancelled"
    assert service.find_appointments("9876543210") == []
    with pytest.raises(ClinicError) as e:
        service.cancel(appt["ref"], "9876543210")
    assert e.value.code == "already_cancelled"


def test_other_people_cannot_touch_a_booking(service):
    appt = book(service)
    with pytest.raises(ClinicError) as e:
        service.cancel(appt["ref"], "9000000000")
    assert e.value.code == "appointment_not_found"
    with pytest.raises(ClinicError) as e:
        service.reschedule("ZZZZZ", "9876543210", "2026-12-04", "11:00")
    assert e.value.code == "appointment_not_found"


def test_reschedule_to_another_doctor(service):
    appt = book(service)
    moved = service.reschedule(appt["ref"], "9876543210", "2026-12-03", "11:00", new_doctor_id="dr-priya-nair")
    assert moved["doctor_id"] == "dr-priya-nair"


def test_patient_data_encrypted_at_rest(service, tmp_path):
    book(service)
    raw = sqlite3.connect(tmp_path / "clinic.db").execute(
        "SELECT patient_name_enc, phone_enc, phone_hash FROM appointments"
    ).fetchone()
    blob = " ".join(raw)
    assert "Rahul" not in blob and "9876543210" not in blob


def test_concurrent_bookings_only_one_wins(service):
    results, errors = [], []

    def attempt(i):
        try:
            results.append(book(service, patient_name=f"Patient {i}", phone=f"98765000{i:02d}"))
        except ClinicError as e:
            errors.append(e.code)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 1
    assert errors == ["slot_taken"] * 7


def test_stats_and_calls(service):
    book(service, call_id="room-1")
    service.start_call("room-1", "web", "en")
    service.finish_call("room-1", {
        "outcome": "booked", "duration_s": 60,
        "latency": {"e2e_ms_all": [700, 900, 1100]}, "cost": {"total_usd": 0.01},
        "transcript": [{"role": "user", "text": "my number is 9876543210"}],
    })
    call = service.get_call("room-1")
    assert call["transcript"][0]["text"] == "my number is [PHONE]"
    stats = service.stats()
    assert stats["latency_ms"]["p50"] == 900
    assert stats["task_completion_rate"] == 1.0
    assert stats["avg_cost_per_minute_usd"] == 0.01
    assert stats["transfers"]["success_rate"] is None


def test_stats_transfer_rate_and_llm_savings(service):
    for i, (transfer, usage) in enumerate([
        ({"requested": 1, "delivered": 1, "live_attempts": 1, "live_ok": 1}, {"llm_input_tokens": 1000, "llm_cached_tokens": 600}),
        ({"requested": 1, "delivered": 1, "live_attempts": 1, "live_fallbacks": 1}, {"llm_input_tokens": 1000, "llm_cached_tokens": 200}),
        ({"requested": 1, "failed": 1}, {"llm_input_tokens": 0, "llm_history_trimmed_tokens": 500}),
    ]):
        service.start_call(f"room-t{i}", "phone", "en")
        service.finish_call(f"room-t{i}", {"outcome": "handoff", "duration_s": 30, "transfer": transfer, "usage": usage,
                                           "cost": {"total_usd": 0.01, "savings": {"llm_cache_usd": 0.001, "history_trim_usd": 0.0002}}})
    t = service.stats()["transfers"]
    assert (t["requested"], t["delivered"], t["failed"]) == (3, 2, 1)
    assert t["success_rate"] == 0.667 and t["live_success_rate"] == 0.5 and t["live_fallbacks"] == 1
    sv = service.stats()["llm_savings"]
    assert sv["cached_tokens"] == 800 and sv["cached_ratio"] == 0.4 and sv["history_trimmed_tokens"] == 500
    assert sv["cache_usd"] == 0.003 and sv["history_trim_usd"] == 0.0006
    assert service.get_call("room-t0")["transfer"]["live_ok"] == 1
