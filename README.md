# fault-triage

Sorts vehicle fault messages into `safety_urgent`, `soon` or `routine` and picks the next step.
It is rule-based and returns a validated Pydantic model.

```python
from fault_triage import classify_message

result = classify_message(
    "No rush, but the pedal sinks a bit further than it used to.",
    alert_code="NONE",
)
result.urgency   # 'safety_urgent'
result.fix_path  # 'immediate_callback_and_tow'
result.reason    # 'message describes soft, sinking or long brake pedal'
```

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

## Rules

| Urgency | When | Fix path |
| --- | --- | --- |
| `safety_urgent` | Soft or sinking pedal, longer stopping, or heavy, catching, loose or shaking steering | `immediate_callback_and_tow` |
| `safety_urgent` | Any other safety alert code, or grinding when stopping, pulling, instability, or any other brake or steering concern | `do_not_drive_advisor_callback` |
| `soon` | Wiper streaking or not clearing the glass, slow defrost, `CP_a004` or a sticking charge port | `priority_booking` |
| `routine` | Everything else, including `HVAC_w003`, `UI_a004` and wiper noise only when parking | `standard_queue` |

Safety codes: `EPAS_w202`, `EPAS_a191`, `BRK_a001`, `BRK_w003`, `ABS_w002`, `ESP_w003`.

- Tone is ignored: calm wording does not lower urgency and alarmed wording does not raise it.
- The model rejects an urgency and fix path that do not belong together, and any safety code that is not `safety_urgent`.
- The original brief did not say how to choose between the two safety fix paths. The split above is an assumption for a service lead to confirm.

## Sorting a batch with a free AI model

```bash
export OPENROUTER_API_KEY=...   # never commit this
.venv/bin/python -m fault_triage.sort_batch messages.csv --model recursive/flint-v1.1:free
```

The model follows [triage_prompt.md](src/fault_triage/triage_prompt.md). Each answer must pass
`FaultTriageResult`, with one retry. It is then compared with `classify_message`, and the more urgent
result wins, so the model can raise urgency but never lower it. Disagreements and missing answers are
marked `needs_review`. `--resume` asks again only for messages with no valid model answer.

Only the message ID, alert code, subject and text are sent, with the customer's own name removed, and
only to providers that OpenRouter lists as not collecting data. Results go to `triage_results.csv`,
which git ignores.

**Run on the 300-message sample batch (`recursive/flint-v1.1:free`):**

| Urgency | Messages |
| --- | --- |
| `safety_urgent` | 105 |
| `soon` | 54 |
| `routine` | 141 |

- Every ID appears exactly once and all 60 hand-checked faults are `safety_urgent`.
- The model alone caught 59 of those 60. It tagged one calm grinding message (MSG-10165) `routine`, and the rules corrected it.
- 11 messages are marked `needs_review` because the model and the rules disagreed.
- 15 messages needed a second run because the model's first replies were unusable.

## Booking service slots

```bash
.venv/bin/python -m fault_triage.book_slots triage_results.csv slots.csv messages.csv --model recursive/flint-v1.1:free
```

Code offers each group of messages only slots that suit them, most urgent first. The model books by
calling a `book_slot` tool once per message, following [booking_prompt.md](src/fault_triage/booking_prompt.md).
The tool refuses a taken slot, a second booking, an unsuitable slot, or a later day for a safety fault
while an earlier one is open. A message the model does not book gets the earliest suitable slot in its
group and is marked `needs_review`. `--resume` asks the model again for those.

| Messages | Slots, in order |
| --- | --- |
| Tow | Service bay |
| Advisor callback | Callback, mobile visit or bay, whichever is earliest |
| `soon` | Mobile visit or bay |
| `routine` | Remote or callback for app, screen and range problems, otherwise mobile visit or bay |

**Result for 16-21 November 2026** ([schedule.csv](schedule.csv), [safety_check.md](safety_check.md)):

- All 300 messages have one slot each, and no slot is used twice.
- **The model booked 145 messages. The fallback booked the other 155**, including 60 safety messages, because the free model often replied without calling the tool and the daily request limit ran out. Those rows are marked `needs_review`.
- **Same-day booking was not possible for every safety fault.** 38 of 105 are on Monday, 52 on Tuesday and 15 on Wednesday. Monday has only 38 suitable slots. The 67 late ones are marked `same_day_missed`, and all 105 carry a do-not-drive note.
- The slots file does not say which service center a slot belongs to, so a customer may be booked at the wrong one. Check this before confirming any booking.

## Prompt note

**Key prompt** (excerpt):

> Classify as safety_urgent if vehicle_alert_code is in EPAS_w202, BRK_a001, BRK_w003, EPAS_a191, ABS_w002, or ESP_w003, OR if the message text describes stopping, steering, or stability symptoms [...] regardless of calm tone, NONE code, or missing the word 'brake'.

**Key booking prompt** (excerpt):

> Call `book_slot` exactly once for each message, with all calls in one reply. [...] For `safety_urgent` messages, fill the earliest day first. [...] Ignore polite or relaxed wording, and ignore "no rush".

**One change made to the output:** the first draft matched only a list of symptom phrases. It caught
all 60 hand-checked faults in the sample batch but missed 13 of 25 newly worded ones, such as "I have to
push the pedal harder to slow the car". It was changed so that any mention of brakes, pedal or steering
goes to an advisor unless the message says they feel normal. The cost is some extra advisor calls.

This change was made by Claude Code while testing its own first draft.

## Limits

- The rules were written after reading the sample batch, so its results flatter them.
- The model sometimes says a complete note was "cut off". This affects the reason, not the tag.
- Keyword rules can still miss a fault that names no brake, pedal or steering part and uses unfamiliar wording.
- In the sample batch, `hand_checked_safety_fault = FALSE` only ever appears on rows nobody checked, so it cannot be used to measure false alarms.
- Message batches contain customer details, so `*.csv` is ignored by git and the tests use paraphrased messages.
