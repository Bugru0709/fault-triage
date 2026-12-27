"""Offline tests: no request is ever sent to a model here."""

import json

from fault_triage import FaultTriageResult
from fault_triage.sort_batch import check_results, load_answered, merge, outgoing, parse_answers

TOW = "immediate_callback_and_tow"
ADVISOR = "do_not_drive_advisor_callback"


def row(message_id="M1", code="NONE", text="The app logs me out.", hand="FALSE"):
    return {
        "message_id": message_id, "vehicle_alert_code": code, "message_subject": "hello",
        "message_text": text, "customer_name": "Alex Sample", "vin_last6": "ABC123",
        "hand_checked_safety_fault": hand,
    }


def answer(urgency, fix_path, code="NONE"):
    return FaultTriageResult(urgency=urgency, fix_path=fix_path, alert_code=code, reason="model")


def reply(*items):
    return json.dumps({"results": list(items)})


def item(message_id="M1", urgency="routine", fix_path="standard_queue"):
    return {"message_id": message_id, "urgency": urgency, "fix_path": fix_path, "reason": "x"}


def test_only_four_fields_are_sent_and_names_are_removed():
    sent = outgoing(row(text="Please call me. Thanks, Alex"))
    assert set(sent) == {"message_id", "alert_code", "subject", "text"}
    assert "Alex" not in json.dumps(sent) and "ABC123" not in json.dumps(sent)


def test_invalid_answers_are_dropped():
    assert parse_answers("not json", [row()]) == {}
    assert parse_answers(reply(item(urgency="critical")), [row()]) == {}
    assert parse_answers(reply(item(fix_path=TOW)), [row()]) == {}
    assert parse_answers(reply(item()), [row(code="BRK_w003")]) == {}
    assert parse_answers(reply(item("OTHER")), [row()]) == {}
    assert parse_answers(reply(item(), item()), [row()]) == {}
    assert list(parse_answers("```json\n" + reply(item()) + "\n```", [row()])) == ["M1"]


def test_model_cannot_lower_a_safety_fault():
    result = merge(row(text="No rush, the pedal sinks."), answer("routine", "standard_queue"))
    assert (result["urgency"], result["fix_path"]) == ("safety_urgent", TOW)
    assert result["source"] == "rules" and result["needs_review"]


def test_model_cannot_replace_a_tow_with_a_callback():
    result = merge(row(text="No rush, the pedal sinks."), answer("safety_urgent", ADVISOR))
    assert result["fix_path"] == TOW and result["needs_review"]


def test_model_can_raise_urgency_and_it_is_flagged():
    result = merge(row(), answer("safety_urgent", ADVISOR))
    assert result["urgency"] == "safety_urgent"
    assert result["source"] == "model" and result["needs_review"]


def test_missing_answer_falls_back_to_the_rules_and_is_flagged():
    result = merge(row(), None)
    assert (result["urgency"], result["source"], result["needs_review"]) == ("routine", "rules", True)


def test_cut_off_note_is_named_in_the_reason():
    text = "Owner says the charge port latch seems to be catching on the"
    assert "cut off" in merge(row(text=text), None)["reason"]
    assert "cut off" not in merge(row(), None)["reason"]
    assert "cut off" not in merge(row(text="Please check it. Thanks, Sam"), None)["reason"]


def test_final_check_finds_missing_ids_and_missed_faults():
    rows = [row("M1", hand="TRUE"), row("M2")]
    good = [{"message_id": "M1", "urgency": "safety_urgent"}, {"message_id": "M2", "urgency": "soon"}]
    assert check_results(rows, good) == []
    assert check_results(rows, good[:1]) and check_results(rows, good + good[:1])
    assert check_results(rows, [{**good[0], "urgency": "soon"}, good[1]])


def test_resume_keeps_only_rows_with_a_model_answer(tmp_path):
    path = tmp_path / "out.csv"
    assert load_answered(str(path)) == {}
    path.write_text("message_id,model_urgency\nM1,soon\nM2,\n", encoding="utf-8")
    assert list(load_answered(str(path))) == ["M1"]
