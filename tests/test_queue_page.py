from datetime import datetime

from fault_triage.book_slots import BAY, MOBILE, REMOTE
from fault_triage.queue_page import actions, add_pasted, load_queue, sort_queue

TOW = "immediate_callback_and_tow"
ADVISOR = "do_not_drive_advisor_callback"
NOW = datetime(2026, 11, 16, 7, 30)


def row(message_id, urgency, fix_path, received_at="2026-11-15T20:00:00", slot_id=""):
    return {"message_id": message_id, "urgency": urgency, "fix_path": fix_path,
            "received_at": received_at, "slot_id": slot_id}


def slot(slot_id, day, slot_type=BAY):
    return {"slot_id": slot_id, "slot_date": day, "slot_start_time": "09:00", "slot_type": slot_type, "status": "open"}


QUEUE = [
    row("M6", "routine", "standard_queue"),
    row("M5", "soon", "priority_booking"),
    row("M1", "safety_urgent", ADVISOR, "2026-11-15T18:00:00"),
    row("M4", "safety_urgent", TOW, "2026-11-15T22:00:00"),
    row("M3", "safety_urgent", TOW),
    row("M2", "safety_urgent", TOW, slot_id="S1"),
]
SLOTS = [slot("S1", "2026-11-16"), slot("S3", "2026-11-21"), slot("S2", "2026-11-20"), slot("R", "2026-11-17", REMOTE)]


def test_order_is_urgency_then_tow_then_oldest_then_lowest_id():
    assert [r["message_id"] for r in sort_queue(QUEUE)] == ["M2", "M3", "M4", "M1", "M5", "M6"]
    assert sort_queue(QUEUE) == sort_queue(QUEUE[::-1])


def test_calm_pasted_brake_fault_lands_after_waiting_tows_and_above_everything_else():
    pasted = add_pasted("Lovely trip! The pedal goes further down than it used to. No rush.", "NONE", QUEUE, SLOTS, "P1", NOW)
    assert (pasted["urgency"], pasted["fix_path"]) == ("safety_urgent", TOW)
    assert [r["message_id"] for r in sort_queue(QUEUE + [pasted])].index("P1") == 3
    assert pasted["slot_id"] == "S2" and pasted["same_day_missed"]
    assert actions(pasted) == "Do-not-drive call, Same day missed"


def test_angry_wiper_noise_lands_at_the_bottom():
    pasted = add_pasted("RIDICULOUS! The wiper grinds when it parks! Call me NOW!", "WIP_w001", QUEUE, SLOTS, "P1", NOW)
    assert sort_queue(QUEUE + [pasted])[-1]["message_id"] == "P1"


def test_two_pasted_messages_never_share_a_slot_and_no_slot_is_flagged():
    queue = list(QUEUE)
    for number in range(3):
        queue.append(add_pasted("The pedal sinks.", "NONE", queue, SLOTS, f"P{number}", NOW))
    assert [r["slot_id"] for r in queue[-3:]] == ["S2", "S3", ""]
    assert queue[-1]["needs_review"]


def test_names_and_vins_never_reach_the_page():
    message = {"message_id": "M1", "received_at": "x", "message_text": "hello", "customer_name": "Alex Sample", "vin_last6": "ABC123"}
    tag = {"message_id": "M1", "urgency": "soon", "fix_path": "priority_booking", "reason": "r", "needs_review": "False"}
    booking = {**slot("S1", "2026-11-18", MOBILE), "message_id": "M1", "same_day_missed": "False", "needs_review": "True"}
    loaded = load_queue([message], [tag], [booking])[0]
    assert "Alex" not in str(loaded) and "ABC123" not in str(loaded) and loaded["needs_review"]
