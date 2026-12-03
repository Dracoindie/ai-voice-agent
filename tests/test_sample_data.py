"""Sample data for the dashboard: seeded once, clearly marked, removable, and never in reports."""

from __future__ import annotations

from clinic_api import sample_data


def test_seed_marks_and_reset_removes_everything(client, app):
    service = app.state.service
    n = sample_data.seed(service, app.state.handoffs, app.state.gaps)
    assert n == 11
    assert sample_data.seed(service) == 0  # only into an empty clinic

    stats = client.get("/api/dashboard/stats").json()
    assert stats["sample_calls"] == 11 and stats["usd_to_inr"] > 0
    assert stats["calls_completed"] == 11 and stats["appointments"]
    calls = client.get("/api/dashboard/calls").json()
    rows = calls if isinstance(calls, list) else calls.get("calls", [])
    assert rows and all(r["sample"] for r in rows)

    removed = client.delete("/api/dashboard/sample-data").json()["removed"]
    assert removed["calls"] == 11 and removed["appointments"] > 0
    stats = client.get("/api/dashboard/stats").json()
    assert stats["sample_calls"] == 0 and stats["calls_completed"] == 0
    assert not stats["appointments"] or sum(stats["appointments"].values()) == 0


def test_perf_report_skips_sample_calls_and_shows_rupees(app, tmp_path):
    from scripts import perf_report

    service = app.state.service
    sample_data.seed(service)
    assert perf_report.load_calls(service.db.path) == []
    assert perf_report.fmt_usd(0.0522).startswith("₹") and perf_report.fmt_usd(None) == "n/a"
