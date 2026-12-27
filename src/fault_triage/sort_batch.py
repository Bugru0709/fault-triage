"""Sort a CSV of fault messages with a free OpenRouter model, checked by the rules.

    python -m fault_triage.sort_batch messages.csv --model MODEL_ID

The model can raise the urgency given by classify_message but never lower it.
"""

import argparse
import csv
import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import ValidationError

from .triage import FaultTriageResult, classify_message

API_URL = "https://openrouter.ai/api/v1/chat/completions"
PROMPT = Path(__file__).with_name("triage_prompt.md").read_text(encoding="utf-8")
COLUMNS = [
    "message_id", "alert_code", "urgency", "fix_path", "reason", "source",
    "needs_review", "model_urgency", "model_fix_path",
]
_URGENCY_RANK = {"routine": 0, "soon": 1, "safety_urgent": 2}


def redact_names(text: str, customer_name: str) -> str:
    for part in customer_name.split():
        if len(part) > 1:
            text = re.sub(rf"\b{re.escape(part)}\b", "[name]", text)
    return text


def outgoing(row: Dict[str, str]) -> Dict[str, str]:
    """The only fields that leave this machine."""
    return {
        "message_id": row["message_id"],
        "alert_code": row["vehicle_alert_code"],
        "subject": redact_names(row["message_subject"], row["customer_name"]),
        "text": redact_names(row["message_text"], row["customer_name"]),
    }


def is_cut_off(text: str) -> bool:
    """True if a note stops mid sentence. A sign-off such as "Thanks, Sam" does not count."""
    text = text.strip()
    signed_off = re.search(r"\bthanks\b[\s,]*\w*$", text, re.IGNORECASE)
    return bool(re.search(r"[a-z,]$", text)) and not signed_off


def parse_answers(content: str, rows: List[Dict[str, str]]) -> Dict[str, FaultTriageResult]:
    """Return the answers that pass FaultTriageResult; anything else is dropped."""
    codes = {row["message_id"]: row["vehicle_alert_code"] for row in rows}
    start, end = content.find("{"), content.rfind("}")
    try:
        items = json.loads(content[start : end + 1])["results"]
    except (ValueError, KeyError, TypeError):
        return {}
    valid: Dict[str, FaultTriageResult] = {}
    seen = set()
    for item in items if isinstance(items, list) else []:
        message_id = item.get("message_id") if isinstance(item, dict) else None
        if message_id not in codes:
            continue
        if message_id in seen:  # Two answers for one message: trust neither.
            valid.pop(message_id, None)
            continue
        seen.add(message_id)
        try:
            valid[message_id] = FaultTriageResult(
                urgency=item.get("urgency"),
                fix_path=item.get("fix_path"),
                reason=item.get("reason"),
                alert_code=codes[message_id],
            )
        except ValidationError:
            pass
    return valid


def merge(row: Dict[str, str], model: Optional[FaultTriageResult]) -> Dict[str, object]:
    """Combine the model answer with the rules. The more urgent result wins."""
    rules = classify_message(
        row["message_text"], row["vehicle_alert_code"], row["message_subject"]
    )

    def severity(result: FaultTriageResult):
        return (
            _URGENCY_RANK[result.urgency],
            result.fix_path == "immediate_callback_and_tow",
        )

    use_model = model is not None and severity(model) >= severity(rules)
    final = model if use_model else rules
    reason = final.reason
    if is_cut_off(row["message_text"]) and "cut off" not in reason.lower():
        reason += "; note was cut off"
    return {
        "message_id": row["message_id"],
        "alert_code": rules.alert_code,
        "urgency": final.urgency,
        "fix_path": final.fix_path,
        "reason": reason,
        "source": "model" if use_model else "rules",
        "needs_review": model is None or severity(model) != severity(rules),
        "model_urgency": model.urgency if model else "",
        "model_fix_path": model.fix_path if model else "",
    }


def ask_model(rows: List[Dict[str, str]], model: str, api_key: str) -> str:
    body = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps([outgoing(row) for row in rows])},
        ],
        # Only use providers that do not store or train on the messages.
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
    return reply["choices"][0]["message"]["content"] or ""


def ask_with_retry(rows, model, api_key) -> Dict[str, FaultTriageResult]:
    """Ask once, then retry once for messages with no valid answer."""
    answers: Dict[str, FaultTriageResult] = {}
    for attempt in range(2):
        missing = [row for row in rows if row["message_id"] not in answers]
        if not missing:
            break
        if attempt:
            time.sleep(10)
        try:
            answers.update(parse_answers(ask_model(missing, model, api_key), missing))
        except urllib.error.HTTPError as error:
            print(f"  request failed: HTTP {error.code} {error.read()[:300]!r}", flush=True)
        except (OSError, ValueError, RuntimeError) as error:
            print(f"  request failed: {error}", flush=True)
    return answers


def load_answered(path: str) -> Dict[str, Dict[str, object]]:
    """Rows of an earlier output file that already hold a valid model answer."""
    if not Path(path).exists():
        return {}
    with open(path, encoding="utf-8", newline="") as handle:
        return {row["message_id"]: row for row in csv.DictReader(handle) if row["model_urgency"]}


def check_results(rows: List[Dict[str, str]], results: List[Dict[str, object]]) -> List[str]:
    """Return a list of problems; empty means the run is complete."""
    problems = []
    if sorted(r["message_id"] for r in results) != sorted(r["message_id"] for r in rows):
        problems.append("message IDs do not match the input exactly once each")
    urgency = {r["message_id"]: r["urgency"] for r in results}
    for row in rows:
        # FALSE on an unchecked row means "nobody looked", so only TRUE is evidence.
        if row.get("hand_checked_safety_fault", "").upper() == "TRUE":
            if urgency.get(row["message_id"]) != "safety_urgent":
                problems.append(f"{row['message_id']} is a hand-checked fault but not safety_urgent")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("csv_file")
    parser.add_argument("--model", required=True, help="an OpenRouter model ID ending in :free")
    parser.add_argument("--output", default="triage_results.csv")
    parser.add_argument("--batch-size", type=int, default=15)
    parser.add_argument("--workers", type=int, default=4, help="groups sent at the same time")
    parser.add_argument(
        "--resume", action="store_true",
        help="keep valid model answers already in the output and only ask for the rest",
    )
    parser.add_argument("--limit", type=int, help="only sort the first N messages")
    args = parser.parse_args()
    if not args.model.endswith(":free"):
        parser.error("--model must be a free model (its ID ends in :free)")
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        parser.error("OPENROUTER_API_KEY is not set")

    with open(args.csv_file, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))[: args.limit]

    done = load_answered(args.output) if args.resume else {}
    todo = [row for row in rows if row["message_id"] not in done]
    batches = [todo[i : i + args.batch_size] for i in range(0, len(todo), args.batch_size)]
    results = [done[row["message_id"]] for row in rows if row["message_id"] in done]
    order = {row["message_id"]: position for position, row in enumerate(rows)}
    with ThreadPoolExecutor(args.workers) as pool:
        replies = pool.map(lambda batch: ask_with_retry(batch, args.model, api_key), batches)
        for batch, answers in zip(batches, replies):
            results += [merge(row, answers.get(row["message_id"])) for row in batch]
            results.sort(key=lambda result: order[result["message_id"]])
            # Saved after every group so a stopped run keeps what it has.
            with open(args.output, "w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(results)
            print(f"{len(results)}/{len(rows)} sorted, {len(answers)}/{len(batch)} valid model answers", flush=True)

    problems = check_results(rows, results)
    print("\n".join(problems) or "All checks passed")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
