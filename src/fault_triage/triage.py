"""Triage of customer fault messages by alert code and described symptoms.

Tone is never an input: "no rush at all" does not lower urgency and "horrible"
does not raise it. When a message is ambiguous, the rules lean towards urgent.
"""

import re
from typing import Dict, List, Literal

from pydantic import BaseModel, model_validator

Urgency = Literal["safety_urgent", "soon", "routine"]
FixPath = Literal[
    "immediate_callback_and_tow",
    "do_not_drive_advisor_callback",
    "priority_booking",
    "standard_queue",
]

SAFETY_CODES = frozenset(
    {"EPAS_w202", "BRK_a001", "BRK_w003", "EPAS_a191", "ABS_w002", "ESP_w003"}
)
KNOWN_CODES = SAFETY_CODES | {"WIP_w001", "CP_a004", "HVAC_w003", "UI_a004", "NONE"}
_CANONICAL_CODE = {code.upper(): code for code in KNOWN_CODES}

ALLOWED_FIX_PATHS: Dict[str, frozenset] = {
    "safety_urgent": frozenset(
        {"immediate_callback_and_tow", "do_not_drive_advisor_callback"}
    ),
    "soon": frozenset({"priority_booking"}),
    "routine": frozenset({"standard_queue"}),
}


class FaultTriageResult(BaseModel):
    urgency: Urgency
    fix_path: FixPath
    alert_code: str
    reason: str

    @model_validator(mode="after")
    def _check_consistency(self) -> "FaultTriageResult":
        if self.fix_path not in ALLOWED_FIX_PATHS[self.urgency]:
            raise ValueError(
                f"fix_path {self.fix_path!r} is not allowed for urgency {self.urgency!r}"
            )
        if self.alert_code in SAFETY_CODES and self.urgency != "safety_urgent":
            raise ValueError(f"alert code {self.alert_code} must be safety_urgent")
        return self


def _rx(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern, re.VERBOSE)


# "Brakes feel completely normal" must not count as a brake symptom, so these
# phrases are removed before matching.
_REASSURANCE = _rx(
    r"""\b(?:brakes?|braking|pedal|steering|steers?)
        (?:\s+and\s+(?:the\s+)?(?:brakes?|pedal|steering|steers?))?
        (?:\s+(?:feels?|felt|is|are|works?|seems?))?
        \s+(?:(?:completely|perfectly|absolutely|totally|all|just|exactly)\s+)*
        (?:normal(?:ly)?|fine|ok|okay|good|as\s+before|(?:the\s+)?same\s+as\s+(?:always|before))\b
        |\bno\s+(?:issues?|problems?)\s+with\s+(?:the\s+|my\s+)?(?:brakes?|pedal|steering)\b
        |\bheated\s+steering\s+wheel\b"""
)

_WIPER = _rx(r"\b(?:wipers?|blades?)\b")
_GRINDING = _rx(r"\b(?:grind\w*|scrap(?:e|es|ing)|rubbing|metal\s+on\s+metal)\b")
_BRAKE_PART = _rx(r"\b(?:brak\w+|pedal)\b")
_COMING_TO_STOP = _rx(
    r"""\b(?:stop(?:s|ping|ped)?|slow(?:s|ing)?\s+(?:down|for|to|at)
        |(?:to|at)\s+a\s+(?:halt|standstill)|pull(?:s|ing)?\s+up
        |(?:at|for)\s+(?:the\s+|a\s+)?(?:red\s+|traffic\s+)?lights?)\b"""
)

_SOFT_PEDAL = _rx(
    r"""\bpedal\b.*\b(?:soft\w*|spong\w+|mushy|squishy|sink\w*|sank|sunk|lower
            |to\s+the\s+floor|(?:right|long\s+way|all\s+the\s+way)\s+down)\b
        |\b(?:soft|spongy|mushy|squishy|sinking)\s+(?:brake\s+)?pedal\b
        |\bpedal\b.*\b(?:feels?|felt|goes|went|is|gets?)
            \s+(?:(?:a|bit|little|really|very|soft|and|too)\s+)*long(?:er)?\b
        |\bbrakes?\b.*\b(?:spongy|mushy|soft|fad(?:e|es|ed|ing))\b
        |\bpedal\s+travel\b.*\b(?:increas\w+|more|longer|further)\b
        |\bpedal\b.*\b(?:go(?:es|ing)?|went|drops?|travels?)\s+(?:\w+\s+){0,2}?(?:further|farther|deeper)\b
        |\bfoot\b.*\bto\s+the\s+floor\b"""
)
_WEAK_BRAKES = _rx(
    r"""\b(?:press|push|pump)\w*\b.*\b(?:pedal|brakes?)\b.*\b(?:harder|further|twice|more)\b
        |\bbrakes?\b.*\b(?:not|n't|barely|hardly)\s+(?:\w+\s+){0,2}?(?:work\w*|hold\w*|bit(?:e|ing)|grip\w*|respond\w*)\b
        |\bbrakes?\s+(?:\w+\s+){0,2}?(?:fail\w*|weak\w*|gone)\b
        |\b(?:car|it)\b.*(?:n't|not)\s+(?:stop|slow)\s+(?:down\s+)?(?:as|properly|quickly|in\s+time|at)\b"""
)
_LONG_STOP = _rx(
    r"""\b(?:longer|further|more\s+(?:room|road|distance|time))
            \s+(?:\w+\s+){0,3}?(?:to|before\s+\w+)\s+(?:stops?|slows?|pulls?\s+up|brakes?|come\s+to\s+a)\b
        |\b(?:stopping|braking)\s+(?:distances?|takes?)\b.*\b(?:long\w*|further|more|increas\w+|grown)\b
        |\b(?:car|it)\s+takes?\s+(?:ages|forever)\s+to\s+(?:stop|slow|come\s+to\s+a)\b
        |\bcar\s+(?:stops|stopped)\s+(?:\w+\s+){0,2}?(?:later|further)\b"""
)
_STEERING_FAULT = _rx(
    r"""\b(?:steering|(?:the|my)\s+wheel(?!\s+(?:arch|cover|cap|trim|bearing|nut)))\b
        .*\b(?:heav(?:y|ier)(?!\s+(?:rain|traffic|load))|stiff\w*|catch\w*|loose\w*
            |shimm\w+|shudder\w*|wobbl\w+|vibrat\w+|shak\w+|jerk\w*|uneven|lock\w*)\b
        |\b(?:heavy|stiff|loose)\s+steering\b
        |\b(?:steering|(?:the|my)\s+wheel)\b.*\bhard(?:er)?\s+to\s+turn\b
        |\bwheel\s+(?:shimm\w+|wobbl\w+|shak\w+)
        |\b(?:shimm\w+|shudder\w*|wobbl\w+|vibrat\w+)\b.*\b(?:steering|(?:the|my)\s+wheel)\b"""
)
_PEDAL_PULSE = _rx(r"\b(?:pedal|brakes?)\b.*\b(?:shudder\w*|judder\w*|puls\w+|grab\w*|vibrat\w+)\b")
_PULLING = _rx(
    r"""\b(?:car|steering|wheel|vehicle|nose|front\s+end|it)\b.*
        \b(?:pull|tug|drift|veer|yank|lean|dive|wobble)(?:s|d|ed|ing)?\b(?!\s+(?:in|into|over|up|out|away|it)\b)"""
)
_DRIFTING = _rx(r"\b(?:veer|drift)(?:s|ed|ing)?\b")
_TO_SIDE = _rx(r"\b(?:to\s+(?:the\s+|one\s+)?)?(?:left|right|side|sideways)\b")
_UNSTABLE = _rx(
    r"""\b(?:car|vehicle|(?:back|rear)\s+end)\s+(?:\w+\s+){0,3}?
        (?:wander(?:s|ed|ing)?|slid|slides|sliding|skid\w*|fishtail\w*|swerv\w+|unstable|unsettled|loose)\b"""
)

# Fallback: symptom lists never cover every phrasing, and a missed brake or
# steering fault is the costliest error. Anything left after _REASSURANCE counts.
_CONTROL_SYSTEM = _rx(r"\b(?:brak(?:e|es|ed|ing)|pedal|steering|steers?)\b")

_STREAK = _rx(r"\b(?:streak\w*|smear\w*)\b")
_WIPER_NOT_CLEARING = _rx(
    r"\b(?:stuck|not\s+clearing|mid\s+sweep|middle\s+of\s+its\s+sweep|half\s?way\s+across)\b"
)
_SLOW_DEFROST = _rx(
    r"""\bdefrost\w*\b.*\b(?:slow|slowly|ages|long|weak|not\s+clear\w*)\b
        |\b(?:windshield|windscreen)\b.*\b(?:ages|forever|slow|slowly|long\s+time)\b.*\bclear\b"""
)
_CHARGE_PORT_STICKING = _rx(
    r"""\bcharg(?:e|ing)\s+(?:port|flap|door)\b.*
        \b(?:stick\w*|stuck|jam\w*|catch\w*|(?:not|n't|fails?\s+to)\s+(?:\w+\s+)?(?:latch|open|close|release))\b"""
)
_PARKING = _rx(r"\bpark(?:s|ed|ing)?\b")


def _sentences(text: str) -> List[str]:
    text = text.lower().replace("\u2019", "'")
    text = _REASSURANCE.sub(" ", " ".join(text.split()))
    return [part.strip() for part in re.split(r"[.!?;]+", text) if part.strip()]


def _is_brake_grinding(sentence: str) -> bool:
    if not _GRINDING.search(sentence):
        return False
    if _BRAKE_PART.search(sentence):
        return True
    return bool(_COMING_TO_STOP.search(sentence)) and not _WIPER.search(sentence)


def _is_split_grinding(sentences: List[str]) -> bool:
    """Catch "There is a grinding sound. It happens whenever I come to a halt."."""
    if any(_WIPER.search(s) for s in sentences):
        return False
    return any(
        _GRINDING.search(first) and _COMING_TO_STOP.search(second)
        for first, second in zip(sentences, sentences[1:])
    )


def _is_pulling(sentence: str) -> bool:
    return bool(_PULLING.search(sentence)) and bool(
        _TO_SIDE.search(sentence)
        or _DRIFTING.search(sentence)
        or _COMING_TO_STOP.search(sentence)
        or _BRAKE_PART.search(sentence)
    )


def _find(sentences: List[str], checks: Dict[str, object]) -> List[str]:
    return [label for label, check in checks.items() if any(check(s) for s in sentences)]


# Reduced ability to stop or steer: the car should be collected, not driven.
_TOW_SYMPTOMS = {
    "soft, sinking or long brake pedal": _SOFT_PEDAL.search,
    "longer stopping distance": _LONG_STOP.search,
    "weak brakes": _WEAK_BRAKES.search,
    "heavy, catching, loose or shaking steering": _STEERING_FAULT.search,
}
# Safety faults where an advisor should speak to the owner first.
_ADVISOR_SYMPTOMS = {
    "grinding when stopping": _is_brake_grinding,
    "pulling or drifting": _is_pulling,
    "pulsing or grabbing brakes": _PEDAL_PULSE.search,
    "car feels unstable": _UNSTABLE.search,
}


def _normalize_code(alert_code: str) -> str:
    code = (alert_code or "").strip()
    return _CANONICAL_CODE.get(code.upper(), code) or "NONE"


def classify_message(
    message_text: str, alert_code: str = "NONE", subject: str = ""
) -> FaultTriageResult:
    """Classify one message. Safety codes and safety symptoms each suffice alone."""
    code = _normalize_code(alert_code)
    sentences = _sentences(subject) + _sentences(message_text)

    tow = _find(sentences, _TOW_SYMPTOMS)
    advisor = _find(sentences, _ADVISOR_SYMPTOMS)
    if "grinding when stopping" not in advisor and _is_split_grinding(sentences):
        advisor.append("grinding when stopping")
    if not tow and not advisor and any(_CONTROL_SYSTEM.search(s) for s in sentences):
        advisor.append("an unspecified brake or steering concern")
    if code in SAFETY_CODES or tow or advisor:
        evidence = [f"safety alert code {code}"] if code in SAFETY_CODES else []
        if tow or advisor:
            evidence.append("message describes " + ", ".join(tow + advisor))
        return FaultTriageResult(
            urgency="safety_urgent",
            fix_path="immediate_callback_and_tow" if tow else "do_not_drive_advisor_callback",
            alert_code=code,
            reason="; ".join(evidence),
        )

    mentions_wiper = code == "WIP_w001" or any(_WIPER.search(s) for s in sentences)
    soon = _find(
        sentences,
        {
            "slow defrosting": _SLOW_DEFROST.search,
            "sticking charge port": _CHARGE_PORT_STICKING.search,
        },
    )
    if mentions_wiper:
        soon += _find(
            sentences,
            {
                "wiper streaking": _STREAK.search,
                "wiper not clearing the glass": _WIPER_NOT_CLEARING.search,
            },
        )
    if code == "CP_a004" and not soon:
        soon.append("charge port fault")
    if soon:
        return FaultTriageResult(
            urgency="soon",
            fix_path="priority_booking",
            alert_code=code,
            reason="message describes " + ", ".join(soon),
        )

    if code in {"HVAC_w003", "UI_a004"}:
        reason = f"alert code {code} with no safety or visibility symptom"
    elif mentions_wiper and any(_PARKING.search(s) for s in sentences):
        reason = "wiper noise when parking only"
    elif code not in KNOWN_CODES:
        reason = f"unrecognised alert code {code}; no triage rule matched the message"
    else:
        reason = "no safety or priority rule matched the message"
    return FaultTriageResult(
        urgency="routine", fix_path="standard_queue", alert_code=code, reason=reason
    )
