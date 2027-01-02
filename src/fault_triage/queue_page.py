"""Queue order and paste-box logic for the Streamlit page (app.py)."""

from datetime import datetime
from typing import Dict, List

from .book_slots import DO_NOT_DRIVE, allowed_slot_types, slot_time
from .triage import classify_message

Row = Dict[str, str]
_URGENCY_ORDER = {"safety_urgent": 0, "soon": 1, "routine": 2}


def queue_key(row: Row):
    """Urgency, then tow before advisor callback, then oldest first, then lowest ID."""
    return (
        _URGENCY_ORDER[row["urgency"]],
        row["fix_path"] != "immediate_callback_and_tow",
        row["received_at"],
        row["message_id"],
    )


def sort_queue(rows: List[Row]) -> List[Row]:
    return [{**row, "place": place} for place, row in enumerate(sorted(rows, key=queue_key), 1)]


def load_queue(messages: List[Row], triage: List[Row], schedule: List[Row]) -> List[Row]:
    """Join text, tag and slot by message ID. Names and VINs are dropped here."""
    text = {m["message_id"]: m for m in messages}
    slots = {s["message_id"]: s for s in schedule}
    return [
        {
            "message_id": t["message_id"],
            "received_at": text[t["message_id"]]["received_at"],
            "urgency": t["urgency"],
            "fix_path": t["fix_path"],
            "reason": t["reason"],
            "message_text": text[t["message_id"]]["message_text"],
            "slot_id": slots[t["message_id"]]["slot_id"],
            "slot_date": slots[t["message_id"]]["slot_date"],
            "slot_start_time": slots[t["message_id"]]["slot_start_time"],
            "slot_type": slots[t["message_id"]]["slot_type"],
            "same_day_missed": slots[t["message_id"]]["same_day_missed"] == "True",
            "needs_review": "True" in (t["needs_review"], slots[t["message_id"]]["needs_review"]),
            "pasted": False,
        }
        for t in triage
    ]


def add_pasted(
    text: str, alert_code: str, queue: List[Row], slots: List[Row], message_id: str, now: datetime
) -> Row:
    """Tag a pasted message with the rules and hold the earliest suitable open slot."""
    result = classify_message(text, alert_code)
    row = {
        "message_id": message_id,
        "received_at": now.isoformat(timespec="seconds"),
        "urgency": result.urgency,
        "fix_path": result.fix_path,
        "reason": result.reason,
        "message_text": text.strip(),
        "slot_id": "", "slot_date": "", "slot_start_time": "", "slot_type": "",
        "same_day_missed": False,
        "needs_review": False,
        "pasted": True,
    }
    used = {r["slot_id"] for r in queue}
    free = sorted((s for s in slots if s["status"] == "open" and s["slot_id"] not in used), key=slot_time)
    request = {**row, "alert_code": result.alert_code, "message_subject": ""}
    for types in allowed_slot_types(request):
        slot = next((s for s in free if s["slot_type"] in types), None)
        if slot:
            row.update({k: slot[k] for k in ("slot_id", "slot_date", "slot_start_time", "slot_type")})
            break
    first_day = min(s["slot_date"] for s in slots)
    row["same_day_missed"] = row["urgency"] == "safety_urgent" and row["slot_date"] != first_day
    row["needs_review"] = not row["slot_id"]
    return row


def actions(row: Row) -> str:
    notes = []
    if row["urgency"] == "safety_urgent":
        notes.append("Do-not-drive call")
    if row["same_day_missed"]:
        notes.append("Same day missed")
    if row["needs_review"]:
        notes.append("Needs review")
    return ", ".join(notes)


__all__ = ["DO_NOT_DRIVE", "actions", "add_pasted", "load_queue", "queue_key", "sort_queue"]
