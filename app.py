"""Morning fault queue. Start with: streamlit run app.py"""

import os
from datetime import date, datetime
from html import escape
from pathlib import Path

import streamlit as st

from fault_triage.book_slots import read_csv
from fault_triage.queue_page import DO_NOT_DRIVE, actions, add_pasted, load_queue, sort_queue

HERE = Path(__file__).parent
DOWNLOADS = Path.home() / "Downloads"
MESSAGES = os.environ.get(
    "FAULT_MESSAGES_CSV", DOWNLOADS / "Overnight Fault Message Batch (16 November 2026).csv"
)
SLOTS = os.environ.get(
    "FAULT_SLOTS_CSV", DOWNLOADS / "Open Service Slots, Week of 16-21 November 2026.csv"
)

CODES = [
    "NONE", "BRK_a001", "BRK_w003", "ABS_w002", "ESP_w003", "EPAS_a191", "EPAS_w202",
    "WIP_w001", "CP_a004", "HVAC_w003", "UI_a004",
]
URGENCY = {"safety_urgent": "Safety urgent", "soon": "Soon", "routine": "Routine"}
FIX_PATH = {
    "immediate_callback_and_tow": "Call now and tow",
    "do_not_drive_advisor_callback": "Do not drive, advisor calls",
    "priority_booking": "Priority booking",
    "standard_queue": "Standard queue",
}
SLOT_TYPE = {
    "service_center_bay": "Service bay",
    "mobile_service_visit": "Mobile visit",
    "remote_ota_or_diagnostic": "Remote",
    "support_callback": "Callback",
}
ROWS_ABOVE_PASTED = 2

st.set_page_config(page_title="Morning fault queue", layout="wide")
st.html(HERE / "style.css")


@st.cache_data
def load(messages, slots):
    queue = load_queue(
        read_csv(messages), read_csv(HERE / "triage_results.csv"), read_csv(HERE / "schedule.csv")
    )
    return queue, read_csv(slots)


def slot_when(row):
    if not row["slot_id"]:
        return "None left"
    day = date.fromisoformat(row["slot_date"])
    return f"{day:%a} {day.day} {day:%b}, {row['slot_start_time']}"


def sentence(text):
    return escape(text[:1].upper() + text[1:])


def result_html(row, total):
    stop = ""
    if row["urgency"] == "safety_urgent":
        late = " No slot is open today. Ask a manager to free one." if row["same_day_missed"] else ""
        stop = f'<p class="stop"><b>{DO_NOT_DRIVE}</b>{late}</p>'
    return f"""<section class="panel result">
      <div>
        <p class="level {row['urgency']}">{URGENCY[row['urgency']]}</p>
        <p class="big">{row['place']}<span>of {total} in the queue</span></p>
      </div>
      <div>
        <div class="specs">
          <div><strong>{FIX_PATH[row['fix_path']]}</strong><small>Fix path</small></div>
          <div><strong>{slot_when(row)}</strong><small>{SLOT_TYPE.get(row['slot_type'], 'Slot')}</small></div>
        </div>
        <p class="why">{sentence(row['reason'])}.</p>
        {stop}
      </div>
    </section>"""


def totals_html(counts):
    return f"""<section class="panel">
      <div>
        <p class="level safety_urgent">{URGENCY['safety_urgent']}</p>
        <p class="big">{counts['safety_urgent']}<span>of {sum(counts.values())} in the queue</span></p>
      </div>
      <div class="totals">
        <div><strong>{counts['soon']}</strong><small>{URGENCY['soon']}</small></div>
        <div><strong>{counts['routine']}</strong><small>{URGENCY['routine']}</small></div>
      </div>
    </section>"""


def row_html(row, show_text):
    snippet = f'<small class="snippet">{escape(row["message_text"])}</small>' if show_text else ""
    cells = f"""<span class="place">{row['place']}</span>
      <span><b>{row['message_id']}</b>{snippet}</span>
      <span><b class="{row['urgency']}">{URGENCY[row['urgency']]}</b><small>{FIX_PATH[row['fix_path']]}</small></span>
      <span>{slot_when(row)}<small>{SLOT_TYPE.get(row['slot_type'], '')}</small></span>
      <span>{'<br>'.join(actions(row).split(', '))}</span>"""
    new = " new" if row["pasted"] else ""
    if not show_text:
        return f'<div class="item{new}"><div class="row">{cells}</div></div>'
    return f"""<details class="item{new}"><summary class="row">{cells}</summary>
      <div class="full"><p>{escape(row['message_text'])}</p><small>{sentence(row['reason'])}</small></div></details>"""


def queue_html(rows, show_text):
    if not rows:
        return '<div class="queue"><p class="none">No messages at this level.</p></div>'
    head = (
        '<div class="row head"><span class="place">Place</span><span>Message</span>'
        "<span>Urgency and fix path</span><span>Slot</span><span>To do</span></div>"
    )
    return f'<div class="queue{"" if show_text else " compact"}">{head}{"".join(row_html(r, show_text) for r in rows)}</div>'


try:
    overnight, slots = load(str(MESSAGES), str(SLOTS))
except FileNotFoundError as error:
    st.error(f"File not found: {error.filename}. The README lists the files this page needs.")
    st.stop()

pasted = st.session_state.setdefault("pasted", [])

st.html(
    '<header class="title"><h1>Morning fault queue</h1>'
    "<p>Most urgent first. Tows come before advisor calls, then the oldest message.</p></header>"
)

form_side, result_side = st.columns([1, 1], gap="large")
with form_side, st.form("paste", border=False):
    text = st.text_area("Customer message", height=301)
    code_side, button_side = st.columns(2, gap="medium", vertical_alignment="bottom")
    code = code_side.selectbox("Alert code", CODES)
    submitted = button_side.form_submit_button("Add to queue", type="primary", width="stretch")
if submitted and text.strip():
    pasted.append(
        add_pasted(text, code, overnight + pasted, slots, f"PASTED-{len(pasted) + 1:02}", datetime.now())
    )
elif submitted:
    form_side.html('<p class="stop">Paste a customer message first.</p>')

queue = sort_queue(overnight + pasted)
latest = next((r for r in queue if pasted and r["message_id"] == pasted[-1]["message_id"]), None)
counts = {u: sum(r["urgency"] == u for r in queue) for u in URGENCY}
result_side.html(result_html(latest, len(queue)) if latest else totals_html(counts))

with st.container(key="controls"):
    filter_side, jump_side, text_side = st.columns([5, 2, 2], vertical_alignment="center")
    chosen = filter_side.segmented_control(
        "Show", ["All", *URGENCY.values()], default="All", key="filter", label_visibility="collapsed"
    )
    jump = bool(latest) and jump_side.toggle("Start at new message", value=True)
    show_text = text_side.toggle("Show message text", value=True)

rows = [r for r in queue if chosen in (None, "All", URGENCY[r["urgency"]])]
if jump and latest in rows:
    rows = rows[max(0, rows.index(latest) - ROWS_ABOVE_PASTED) :]
st.html(queue_html(rows, show_text))
