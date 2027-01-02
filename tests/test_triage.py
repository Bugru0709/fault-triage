"""Messages are paraphrased from the 16 November 2026 batch, not quoted: the
originals are customer correspondence. MSG ids show which case each one mirrors.
"""

import pytest
from pydantic import ValidationError

from fault_triage import SAFETY_CODES, FaultTriageResult, classify_message

TOW = "immediate_callback_and_tow"
ADVISOR = "do_not_drive_advisor_callback"


def assert_result(result, urgency, fix_path):
    assert (result.urgency, result.fix_path) == (urgency, fix_path), result.reason


@pytest.mark.parametrize(
    "code, urgency, fix_path",
    [
        ("EPAS_w202", "safety_urgent", ADVISOR),
        ("EPAS_a191", "safety_urgent", ADVISOR),
        ("BRK_a001", "safety_urgent", ADVISOR),
        ("BRK_w003", "safety_urgent", ADVISOR),
        ("ABS_w002", "safety_urgent", ADVISOR),
        ("ESP_w003", "safety_urgent", ADVISOR),
        ("CP_a004", "soon", "priority_booking"),
        ("WIP_w001", "routine", "standard_queue"),
        ("HVAC_w003", "routine", "standard_queue"),
        ("UI_a004", "routine", "standard_queue"),
        ("NONE", "routine", "standard_queue"),
    ],
)
def test_every_alert_code_on_its_own(code, urgency, fix_path):
    result = classify_message("A message came up on the screen, please advise.", code)
    assert_result(result, urgency, fix_path)
    assert result.alert_code == code


@pytest.mark.parametrize("code", sorted(SAFETY_CODES))
def test_reassuring_text_never_downgrades_a_safety_code(code):
    result = classify_message("No rush, everything feels completely normal.", code)
    assert result.urgency == "safety_urgent"


@pytest.mark.parametrize("code", sorted(SAFETY_CODES))
def test_safety_code_with_soft_pedal_is_towed(code):
    assert_result(classify_message("The pedal feels spongy.", code), "safety_urgent", TOW)


@pytest.mark.parametrize(
    "text, fix_path",
    [
        # Like MSG-10002
        ("No hurry, I love the car. The brake pedal is a little softer than before "
         "and sinks a bit further on the off-ramp. Any slot is fine.", TOW),
        # Like MSG-10127
        ("Pedal feels soft tonight and stopping takes a little longer.", TOW),
        # Like MSG-10036
        ("There's a grinding feeling whenever I stop at a red light. Probably nothing.", ADVISOR),
        # Like MSG-10062
        ("The car tugs to the left as I come to a stop. It is subtle.", ADVISOR),
        # Like MSG-10230
        ("Steering is heavy and sometimes catches when I turn in a car park.", TOW),
        # Like MSG-10219
        ("The steering wheel starts to shimmy in my hands at motorway speed.", TOW),
        # Like MSG-10278
        ("The steering feels loose at highway speed.", TOW),
    ],
)
def test_calm_safety_faults_without_a_code(text, fix_path):
    assert_result(classify_message(text, "NONE"), "safety_urgent", fix_path)


@pytest.mark.parametrize(
    "text",
    [
        "The car takes longer to stop than it did.",
        "It takes forever to come to a halt.",
        "My foot goes almost to the floor before anything happens.",
        "There is a grinding sound. It happens whenever I come to a standstill.",
        "The car drifts sideways when I slow down.",
        "It veers left as I pull up at a junction.",
    ],
)
def test_faults_that_never_say_brake(text):
    assert "brake" not in text.lower()
    assert classify_message(text).urgency == "safety_urgent"


def test_gaps_found_with_the_acceptance_messages():
    # Like MSG-10309: a polite trip report with a long pedal near the end.
    calm = "Lovely weekend trip! The pedal goes further down than before until the car slows. No rush."
    assert_result(classify_message(calm), "safety_urgent", TOW)
    # Like MSG-10303: slow defrosting without the word "defrost".
    cold = "Heat is weak and the windshield takes ages to clear in the mornings."
    assert_result(classify_message(cold, "HVAC_w003"), "soon", "priority_booking")


def test_unlisted_brake_or_steering_wording_goes_to_an_advisor():
    result = classify_message("Steering clicks when I go round corners. No rush.")
    assert_result(result, "safety_urgent", ADVISOR)
    assert "unspecified" in result.reason


def test_safety_symptom_overrides_a_trivial_code_and_can_sit_in_the_subject():
    assert classify_message("The brake pedal sinks.", "UI_a004").urgency == "safety_urgent"
    assert classify_message("Please call me.", subject="pedal feels soft").urgency == "safety_urgent"


@pytest.mark.parametrize("code", ["WIP_w001", "NONE"])
@pytest.mark.parametrize(
    "text",
    [
        # Like MSG-10035
        "The wiper arm makes an AWFUL grinding noise when it parks, really alarming! "
        "The wipers clear the glass fine.",
        "HORRIBLE wiper grinding when it stops at the bottom!!! It scared me!",
    ],
)
def test_loud_parking_only_wiper_noise_is_routine(text, code):
    assert_result(classify_message(text, code), "routine", "standard_queue")


@pytest.mark.parametrize(
    "text, code",
    [
        ("The driver side wiper leaves a big streak right across my eyeline.", "WIP_w001"),
        ("Wiper streaks across my view, and it grinds when it parks.", "WIP_w001"),
        ("The defrost is really slow to clear the windscreen.", "HVAC_w003"),
        ("The charge port door sticks partway when I press the button.", "CP_a004"),
        ("The wipers stopped halfway across the glass in the rain.", "WIP_w001"),
    ],
)
def test_visibility_and_charge_port_faults_are_soon(text, code):
    assert_result(classify_message(text, code), "soon", "priority_booking")


@pytest.mark.parametrize(
    "text, code",
    [
        ("The heater fan whistles on the lowest setting.", "HVAC_w003"),
        ("The touchscreen rebooted twice. Brakes and steering feel normal.", "UI_a004"),
        ("Clunk over speed bumps. The brakes feel just the same as always.", "NONE"),
        ("The pedal feels normal after a long drive, just a rattle in the dash.", "NONE"),
        ("The charging cable is stiff and hard to pull out of the wall unit.", "NONE"),
    ],
)
def test_routine_messages_are_not_escalated(text, code):
    assert_result(classify_message(text, code), "routine", "standard_queue")


def test_code_is_normalised_and_unknown_code_is_named_in_the_reason():
    assert classify_message("Hello", " brk_W003 ").alert_code == "BRK_w003"
    assert classify_message("Hello", "").alert_code == "NONE"
    assert "unrecognised alert code XYZ_1" in classify_message("Hello", "XYZ_1").reason


@pytest.mark.parametrize(
    "fields",
    [
        {"urgency": "critical", "fix_path": TOW, "alert_code": "NONE"},
        {"urgency": "soon", "fix_path": "tow", "alert_code": "NONE"},
        {"urgency": "safety_urgent", "fix_path": "standard_queue", "alert_code": "NONE"},
        {"urgency": "routine", "fix_path": TOW, "alert_code": "NONE"},
        {"urgency": "routine", "fix_path": "standard_queue", "alert_code": "BRK_a001"},
    ],
)
def test_model_rejects_invalid_or_inconsistent_results(fields):
    with pytest.raises(ValidationError):
        FaultTriageResult(reason="test", **fields)
