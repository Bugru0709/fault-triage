"""Book one service slot for every tagged message, using a booking tool.

    python -m fault_triage.book_slots triage_results.csv slots.csv messages.csv --model MODEL_ID

Code decides which slots each group of messages may use, most urgent first. The
model picks within that by calling book_slot once per message. Every call is
checked, and a message the model fails to book gets the earliest slot left.
"""

import argparse
import csv
import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Tuple

from pydantic import BaseModel, ValidationError

from .sort_batch import API_URL, outgoing

PROMPT = Path(__file__).with_name("booking_prompt.md").read_text(encoding="utf-8")
Row = Dict[str, str]

BAY, MOBILE = "service_center_bay", "mobile_service_visit"
REMOTE, CALLBACK = "remote_ota_or_diagnostic", "support_callback"

DO_NOT_DRIVE = "Tell the customer today: do not drive the car."
BOOKING_COLUMNS = [
    "message_id", "urgency", "fix_path", "slot_id", "slot_date", "slot_start_time",
    "duration_minutes", "slot_type", "bay_id", "technician_id", "same_day_missed",
    "customer_note", "booked_by", "needs_review", "reason",
]
# The public schedule holds no free text and no staff or bay details.
SCHEDULE_COLUMNS = [
    "message_id", "urgency", "fix_path", "slot_id", "slot_date", "slot_start_time",
    "duration_minutes", "slot_type", "same_day_missed", "customer_note", "needs_review",
]

_SOFTWARE = re.compile(
    r"\b(?:app|login|log(?:s|ging)? (?:me|him|her|in)|password|phone key|key card|key pairing|(?:touch)?screen (?:re\w+|froze|keeps)"
    r"|screen brightness|camera|account|range|battery|charg(?:es|ing) (?:stops|stopped|noticeably|session)"
    r"|stopped charging|supercharger session|profile|seat memory|chime)\b",
    re.IGNORECASE,
)

BOOK_SLOT_TOOL = {
    "type": "function",
    "function": {
        "name": "book_slot",
        "description": "Book one open service slot for one fault message.",
        "parameters": {
            "type": "object",
            "properties": {
                "message_id": {"type": "string"},
                "slot_id": {"type": "string"},
                "reason": {"type": "string", "description": "Under 15 words, no names."},
            },
            "required": ["message_id", "slot_id", "reason"],
        },
    },
}


class BookSlotCall(BaseModel):
    message_id: str
    slot_id: str
    reason: str


def tier(message: Row) -> int:
    """0 tow, 1 advisor callback, 2 soon, 3 routine."""
    if message["urgency"] == "safety_urgent":
        return 0 if message["fix_path"] == "immediate_callback_and_tow" else 1
    return 2 if message["urgency"] == "soon" else 3


def allowed_slot_types(message: Row) -> List[List[str]]:
    """Suitable slot types, as groups to try in order. Within a group, earliest wins."""
    level = tier(message)
    if level == 0:
        return [[BAY]]
    if level == 1:
        return [[CALLBACK, MOBILE, BAY]]
    if level == 3 and (
        message["alert_code"] == "UI_a004"
        or _SOFTWARE.search(f"{message['message_subject']} {message['message_text']}")
    ):
        return [[REMOTE, CALLBACK], [MOBILE, BAY]]
    return [[MOBILE, BAY]]


def slot_time(slot: Row) -> Tuple[str, str, str]:
    return slot["slot_date"], slot["slot_start_time"], slot["slot_id"]


def plan_slots(messages: List[Row], slots: List[Row]) -> Dict[str, Row]:
    """Give each message the earliest suitable slot, in priority order."""
    free = sorted((s for s in slots if s["status"] == "open"), key=slot_time)
    plan = {}
    for message in sorted(messages, key=lambda m: (tier(m), m["received_at"])):
        for types in allowed_slot_types(message):
            slot = next((s for s in free if s["slot_type"] in types), None)
            if slot:
                free.remove(slot)
                plan[message["message_id"]] = slot
                break
        else:
            raise RuntimeError(f"no suitable slot left for {message['message_id']}")
    return plan


class BookingDesk:
    """Holds one group of messages and their slots, and applies the booking rules."""

    def __init__(self, messages: List[Row], slots: List[Row]):
        self.messages = {m["message_id"]: m for m in messages}
        self.slots = {s["slot_id"]: s for s in sorted(slots, key=slot_time)}
        self.booked: Dict[str, Tuple[Row, str, str]] = {}

    def open_slots(self) -> List[Row]:
        taken = {slot["slot_id"] for slot, _, _ in self.booked.values()}
        return [s for s in self.slots.values() if s["slot_id"] not in taken]

    def unbooked(self) -> List[Row]:
        return [m for m in self.messages.values() if m["message_id"] not in self.booked]

    def book_slot(self, message_id: str, slot_id: str, reason: str) -> str:
        """Return "" if booked, otherwise why the call was refused."""
        message = self.messages.get(message_id)
        if message is None:
            return "unknown message_id"
        if message_id in self.booked:
            return "this message already has a slot"
        open_slots = self.open_slots()
        slot = next((s for s in open_slots if s["slot_id"] == slot_id), None)
        if slot is None:
            return "this slot is taken or was not offered"
        if not any(slot["slot_type"] in types for types in allowed_slot_types(message)):
            return f"{slot['slot_type']} does not suit this fault"
        if message["urgency"] == "safety_urgent" and slot["slot_date"] > min(
            s["slot_date"] for s in open_slots
        ):
            return "a slot on an earlier day is still open for this safety fault"
        self.booked[message_id] = (slot, "model", reason)
        return ""

    def book_rest(self) -> None:
        for message in self.unbooked():
            slot = self.open_slots()[0]
            self.booked[message["message_id"]] = (slot, "fallback", "earliest suitable slot left")


def request_calls(desk: BookingDesk, refused: List[dict], model: str, api_key: str) -> List[dict]:
    payload = {
        "messages": [{**outgoing(m), "urgency": m["urgency"]} for m in desk.unbooked()],
        "open_slots": [
            {k: s[k] for k in ("slot_id", "slot_date", "slot_start_time", "duration_minutes", "slot_type")}
            for s in desk.open_slots()
        ],
    }
    if refused:
        payload["refused"] = refused
    body = {
        "model": model,
        "temperature": 0,
        # Reasoning models can use up a default reply limit before calling the tool.
        "max_tokens": 60000,
        "reasoning": {"effort": "low"},
        "tools": [BOOK_SLOT_TOOL],
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps(payload)},
        ],
        "provider": {"data_collection": "deny"},
    }
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        reply = json.load(response)
    if "choices" not in reply:
        raise RuntimeError(f"model error: {reply.get('error')}")
    choice = reply["choices"][0]
    calls = choice["message"].get("tool_calls") or []
    if not calls:
        raise RuntimeError(f"no tool calls, finish_reason={choice.get('finish_reason')}")
    return calls


def run_calls(desk: BookingDesk, calls: List[dict]) -> List[dict]:
    """Apply tool calls in order and return the refused ones."""
    refused = []
    for call in calls:
        function = call.get("function") or {}
        try:
            booking = BookSlotCall.model_validate_json(function.get("arguments") or "")
        except ValidationError:
            refused.append({"error": "book_slot arguments were not valid"})
            continue
        if function.get("name") != "book_slot":
            refused.append({"message_id": booking.message_id, "error": "unknown tool"})
            continue
        error = desk.book_slot(booking.message_id, booking.slot_id, booking.reason)
        if error:
            refused.append(
                {"message_id": booking.message_id, "slot_id": booking.slot_id, "error": error}
            )
    return refused


def book_group(messages, slots, model, api_key, attempts=2) -> BookingDesk:
    desk, refused, notes = BookingDesk(messages, slots), [], []
    for attempt in range(attempts):
        if not desk.unbooked():
            break
        if attempt:
            time.sleep(5)
        try:
            refused = run_calls(desk, request_calls(desk, refused, model, api_key))
            notes.append(f"{len(refused)} refused")
        except urllib.error.HTTPError as error:
            notes.append(f"HTTP {error.code}")
        except (OSError, ValueError, RuntimeError) as error:
            notes.append(str(error)[:120])
    left = len(desk.unbooked())
    desk.book_rest()
    print(f"{messages[0]['urgency']} {slots[0]['slot_type']}: {len(messages) - left}/{len(messages)} "
          f"booked by the model ({', '.join(notes)})", flush=True)
    return desk


def make_groups(messages: List[Row], plan: Dict[str, Row], size: int):
    """Split into groups where every slot suits every message, so any pairing is valid."""
    buckets: Dict[tuple, List[Row]] = {}
    for message in sorted(messages, key=lambda m: slot_time(plan[m["message_id"]])):
        key = (tier(message), plan[message["message_id"]]["slot_type"])
        buckets.setdefault(key, []).append(message)
    for key in sorted(buckets):
        bucket = buckets[key]
        for i in range(0, len(bucket), size):
            group = bucket[i : i + size]
            yield group, [plan[m["message_id"]] for m in group]


def booking_row(message: Row, slot: Row, booked_by: str, reason: str, first_day: str) -> Row:
    safety = message["urgency"] == "safety_urgent"
    return {
        **{k: message[k] for k in ("message_id", "urgency", "fix_path")},
        **{k: slot[k] for k in BOOKING_COLUMNS if k in slot},
        "same_day_missed": str(safety and slot["slot_date"] > first_day),
        "customer_note": DO_NOT_DRIVE if safety else "",
        "booked_by": booked_by,
        "needs_review": str(booked_by != "model"),
        "reason": reason,
    }


def check_bookings(messages: List[Row], slots: List[Row], bookings: List[Row]) -> List[str]:
    """Return a list of problems; empty means every rule holds."""
    problems = []
    by_id = {m["message_id"]: m for m in messages}
    open_ids = {s["slot_id"] for s in slots if s["status"] == "open"}
    if sorted(b["message_id"] for b in bookings) != sorted(by_id):
        problems.append("not every message has exactly one booking")
    used = [b["slot_id"] for b in bookings]
    if len(set(used)) != len(used):
        problems.append("a slot is used twice")
    if not set(used) <= open_ids:
        problems.append("a booking uses a slot that is not open")
    for booking in bookings:
        message = by_id.get(booking["message_id"])
        if message is None:
            continue
        types = sum(allowed_slot_types(message), [])
        if booking["slot_type"] not in types:
            problems.append(f"{booking['message_id']} is in an unsuitable slot")
        if booking["urgency"] != "safety_urgent":
            continue
        earlier_free = any(
            s["slot_date"] < booking["slot_date"] and s["slot_type"] in types
            for s in slots if s["slot_id"] in open_ids - set(used)
        )
        overtaken = any(
            other["urgency"] != "safety_urgent" and other["slot_type"] in types
            and other["slot_date"] < booking["slot_date"]
            for other in bookings
        )
        if earlier_free or overtaken:
            problems.append(f"{booking['message_id']} waits although an earlier suitable day was possible")
    return problems


def safety_report(messages: List[Row], bookings: List[Row], problems: List[str]) -> str:
    """Markdown report with IDs, tags and dates only: it is published."""
    booked = {b["message_id"]: b for b in bookings}
    hand = [m for m in messages if m["hand_checked_safety_fault"].upper() == "TRUE"]
    missed = [m["message_id"] for m in hand if m["urgency"] != "safety_urgent"]
    model_missed = [m["message_id"] for m in hand if m["model_urgency"] != "safety_urgent"]
    safety = [m for m in messages if m["urgency"] == "safety_urgent"]
    first_day = min(b["slot_date"] for b in bookings)
    late = [m for m in hand if booked[m["message_id"]]["slot_date"] > first_day]
    all_late = [m for m in safety if booked[m["message_id"]]["slot_date"] > first_day]
    unchecked = [m["message_id"] for m in safety if m not in hand]
    routine = [m["message_id"] for m in messages if m["urgency"] == "routine"]
    sample = sorted(random.Random(0).sample(routine, min(10, len(routine))))

    def ids(values: List[str]) -> str:
        return ", ".join(values) or "none"

    lines = [
        "# Safety check",
        "",
        "Generated by `fault_triage.book_slots` on every run. It holds message IDs, tags and dates only.",
        "",
        f"**Result: {'FAIL' if missed or problems else 'PASS'}**",
        "",
        "## Caught or missed",
        "",
        "Compared with the messages Hannah Lindqvist checked by hand.",
        "",
        f"- Missed faults: {ids(missed)}",
        f"- Final tags: {len(hand) - len(missed)} of {len(hand)} tagged `safety_urgent`",
        f"- Model alone: {len(hand) - len(model_missed)} of {len(hand)}. "
        f"Corrected by the rules: {ids(model_missed)}",
        "",
        "## When they are booked",
        "",
        f"- Hand-checked faults with a slot on {first_day}: {len(hand) - len(late)} of {len(hand)}",
        f"- All safety messages with a slot on {first_day}: {len(safety) - len(all_late)} of {len(safety)}",
        "- Every safety message carries a do-not-drive note for the customer.",
        "",
        "Hand-checked faults that missed the same day:",
        "",
        "| Message | Fix path | Booked for |",
        "| --- | --- | --- |",
    ]
    lines += [
        f"| {m['message_id']} | `{m['fix_path']}` | {booked[m['message_id']]['slot_date']} |"
        for m in sorted(late, key=lambda m: (booked[m["message_id"]]["slot_date"], m["message_id"]))
    ]
    lines += [
        "",
        "## Booking rules",
        "",
        *([f"- {p}" for p in problems] or [
            "- All passed: one booking per message, no slot used twice, every slot suits the fault, "
            "and no safety fault waits behind a less urgent message for a slot it could use."
        ]),
        "",
        "## What this cannot tell us",
        "",
        f"- **False alarms.** All {len(hand)} hand-checked rows are real faults. `FALSE` on the other "
        f"{len(messages) - len(hand)} rows only means nobody checked them.",
        "- **New wording.** The rules were written after reading this batch, so the result may look "
        "better than it would on new messages.",
        "",
        f"**Still to check by hand:** the other {len(unchecked)} messages tagged `safety_urgent`: {ids(unchecked)}",
        "",
        f"**Spot check, {len(sample)} random `routine` messages:** {ids(sample)}",
        "",
    ]
    return "\n".join(lines)


def read_csv(path: str) -> List[Row]:
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: str, columns: List[str], rows: List[Row]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("triage_csv")
    parser.add_argument("slots_csv")
    parser.add_argument("messages_csv")
    parser.add_argument("--model", required=True, help="an OpenRouter model ID ending in :free")
    parser.add_argument("--group-size", type=int, default=15)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--resume", action="store_true", help="only ask again for fallback bookings")
    parser.add_argument("--attempts", type=int, default=2, help="requests per group")
    parser.add_argument("--max-groups", type=int, help="stop after this many groups, most urgent first")
    args = parser.parse_args()
    if not args.model.endswith(":free"):
        parser.error("--model must be a free model (its ID ends in :free)")
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        parser.error("OPENROUTER_API_KEY is not set")

    originals = {m["message_id"]: m for m in read_csv(args.messages_csv)}
    messages = [{**originals[t["message_id"]], **t} for t in read_csv(args.triage_csv)]
    slots = read_csv(args.slots_csv)
    first_day = min(s["slot_date"] for s in slots)
    plan, booked = plan_slots(messages, slots), {}
    if args.resume and Path("bookings.csv").exists():
        slot_by_id = {s["slot_id"]: s for s in slots}
        earlier = read_csv("bookings.csv")
        plan = {b["message_id"]: slot_by_id[b["slot_id"]] for b in earlier}
        booked = {b["message_id"]: b for b in earlier}

    todo = [m for m in messages if booked.get(m["message_id"], {}).get("booked_by") != "model"]
    groups = list(make_groups(todo, plan, args.group_size))
    if args.max_groups and args.resume:
        groups = groups[: args.max_groups]
    with ThreadPoolExecutor(args.workers) as pool:
        for desk in pool.map(lambda g: book_group(g[0], g[1], args.model, api_key, args.attempts), groups):
            for message_id, (slot, booked_by, reason) in desk.booked.items():
                booked[message_id] = booking_row(
                    desk.messages[message_id], slot, booked_by, reason, first_day
                )
    bookings = [booked[m["message_id"]] for m in messages]
    problems = check_bookings(messages, slots, bookings)
    write_csv("bookings.csv", BOOKING_COLUMNS, bookings)
    write_csv("schedule.csv", SCHEDULE_COLUMNS, bookings)
    Path("safety_check.md").write_text(safety_report(messages, bookings, problems), encoding="utf-8")
    print("\n".join(problems) or "All checks passed")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
