"""Offline tests: no request is ever sent to a model here."""

import json

import pytest

from fault_triage import book_slots as bs

TOW = "immediate_callback_and_tow"
ADVISOR = "do_not_drive_advisor_callback"
MON, TUE = "2026-11-16", "2026-11-17"


def message(message_id, urgency="routine", fix_path="standard_queue", text="Clunk over bumps.", code="NONE"):
    return {
        "message_id": message_id, "urgency": urgency, "fix_path": fix_path, "alert_code": code,
        "vehicle_alert_code": code, "message_subject": "hello", "message_text": text,
        "customer_name": "Alex Sample", "vin_last6": "ABC123", "received_at": message_id,
        "hand_checked_safety_fault": "FALSE", "model_urgency": urgency,
    }


def slot(slot_id, day=MON, slot_type=bs.BAY, status="open"):
    return {
        "slot_id": slot_id, "slot_date": day, "slot_start_time": "09:00", "duration_minutes": "60",
        "slot_type": slot_type, "bay_id": "BAY-01", "technician_id": "TECH-01", "status": status,
    }


def rows(messages, assigned):
    return [bs.booking_row(m, s, "model", "x", MON) for m, s in zip(messages, assigned)]


def test_safety_is_planned_before_a_wiper_question():
    wiper = message("M1", text="The wiper is noisy when parking.")
    brake = message("M2", "safety_urgent", TOW)
    plan = bs.plan_slots([wiper, brake], [slot("S1"), slot("S2", TUE)])
    assert plan["M2"]["slot_id"] == "S1" and plan["M1"]["slot_id"] == "S2"


def test_safety_never_gets_a_remote_slot_and_tow_needs_a_bay():
    slots = [slot("R", slot_type=bs.REMOTE), slot("C", slot_type=bs.CALLBACK), slot("B", TUE)]
    assert bs.plan_slots([message("M1", "safety_urgent", TOW)], slots)["M1"]["slot_id"] == "B"
    assert bs.plan_slots([message("M1", "safety_urgent", ADVISOR)], slots)["M1"]["slot_id"] == "C"


def test_software_problems_use_remote_slots_and_closed_slots_are_skipped():
    slots = [slot("X", slot_type=bs.REMOTE, status="booked"), slot("B"), slot("R", TUE, bs.REMOTE)]
    app = message("M1", text="The app keeps asking for my password.")
    assert bs.plan_slots([app], slots)["M1"]["slot_id"] == "R"


def test_wanting_a_fault_logged_does_not_make_it_a_software_problem():
    fan = message("M1", text="The heater fan whines, just wanted it logged.")
    assert bs.allowed_slot_types(fan) == [[bs.MOBILE, bs.BAY]]


def test_book_slot_refuses_broken_rules():
    desk = bs.BookingDesk(
        [message("M1", "safety_urgent", TOW), message("M2", "safety_urgent", TOW)],
        [slot("S1"), slot("S2", TUE), slot("R", slot_type=bs.REMOTE)],
    )
    assert "suit" in desk.book_slot("M1", "R", "x")
    assert "earlier day" in desk.book_slot("M1", "S2", "x")
    assert "unknown" in desk.book_slot("M9", "S1", "x")
    assert desk.book_slot("M1", "S1", "x") == ""
    assert "already" in desk.book_slot("M1", "S2", "x")
    assert "taken" in desk.book_slot("M2", "S1", "x")


def call(message_id, slot_id):
    arguments = json.dumps({"message_id": message_id, "slot_id": slot_id, "reason": "x"})
    return {"function": {"name": "book_slot", "arguments": arguments}}


def test_refused_call_is_retried_with_the_error(monkeypatch):
    seen = []

    def fake(desk, refused, model, api_key):
        seen.append(list(refused))
        return [call("M1", "S1"), call("M2", "S1")] if len(seen) == 1 else [call("M2", "S2")]

    monkeypatch.setattr(bs, "request_calls", fake)
    monkeypatch.setattr(bs.time, "sleep", lambda _: None)
    desk = bs.book_group([message("M1"), message("M2")], [slot("S1"), slot("S2")], "m", "k")
    assert seen[0] == [] and "taken" in seen[1][0]["error"]
    assert {k: v[1] for k, v in desk.booked.items()} == {"M1": "model", "M2": "model"}


def test_message_the_model_never_books_gets_a_flagged_fallback(monkeypatch):
    monkeypatch.setattr(bs, "request_calls", lambda *a: [])
    monkeypatch.setattr(bs.time, "sleep", lambda _: None)
    desk = bs.book_group([message("M1")], [slot("S1")], "m", "k")
    booked_slot, booked_by, reason = desk.booked["M1"]
    row = bs.booking_row(desk.messages["M1"], booked_slot, booked_by, reason, MON)
    assert row["slot_id"] == "S1" and row["needs_review"] == "True"


def test_late_safety_booking_is_flagged_with_a_do_not_drive_note():
    row = rows([message("M1", "safety_urgent", TOW)], [slot("S1", TUE)])[0]
    assert row["same_day_missed"] == "True" and "do not drive" in row["customer_note"]


def test_check_finds_double_bookings_missing_rows_and_overtaken_safety():
    messages = [message("M1", "safety_urgent", TOW), message("M2")]
    slots = [slot("S1"), slot("S2", TUE)]
    assert bs.check_bookings(messages, slots, rows(messages, slots)) == []
    assert bs.check_bookings(messages, slots, rows(messages, slots)[:1])
    assert "a slot is used twice" in bs.check_bookings(messages, slots, rows(messages, [slots[0]] * 2))
    assert any("waits" in p for p in bs.check_bookings(messages, slots, rows(messages, slots[::-1])))


@pytest.mark.parametrize("urgency, result", [("safety_urgent", "PASS"), ("routine", "FAIL")])
def test_report_result_and_privacy(urgency, result):
    fault = {**message("M1", urgency, TOW), "hand_checked_safety_fault": "TRUE"}
    report = bs.safety_report([fault], rows([fault], [slot("S1")]), [])
    assert f"Result: {result}" in report
    assert "Alex" not in report and "Clunk" not in report


def test_public_schedule_has_no_free_text_or_staff_details():
    assert not {"reason", "bay_id", "technician_id"} & set(bs.SCHEDULE_COLUMNS)
