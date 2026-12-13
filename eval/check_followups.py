"""
Follow-up questions keep their context: event follow-ups and relative dates.

    python eval/check_followups.py

No Gemini calls: the LLM is a fake that records every prompt it is sent and
returns a canned rewrite (for the history-aware rewrite step) or a canned answer.
Runs on a throw-away copy of data/app.db (so Places are real) with fixed events
and a frozen clock: Sunday 13 December 2026, 19:56 Malaysia time.
"""

import datetime as dt
import os
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.getcwd())
TMP = tempfile.mkdtemp()
_db_copy = os.path.join(TMP, "app.db")
if os.path.exists(os.path.join("data", "app.db")):
    shutil.copy(os.path.join("data", "app.db"), _db_copy)
os.environ["APP_DB_PATH"] = _db_copy

from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402
from langchain_core.runnables import RunnableLambda  # noqa: E402

from core import events_db as db  # noqa: E402
from core.event_context import events_document, is_follow_up, named_events  # noqa: E402
from core.rag_chain import (ANSWER_PROMPT, CONTEXTUALIZE_PROMPT, answer_stream, build_chat_pipeline,  # noqa: E402
                            memory_message, today_label)

failures = []


def check(name, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        failures.append(name)


# ── fixed events and clock ───────────────────────────────────────────────
NOW = dt.datetime(2026, 12, 13, 19, 56)
db.set_now(NOW)
db.init_db()
with sqlite3.connect(_db_copy) as conn:
    conn.execute("DELETE FROM events")
ELECTION = "Announcement: MMU SRC Election 2026 – Faculty Level Election Day (FAC-MU MAHAMIRU)"
BASE = dict(all_day=0, venue_location_id="", venue_text="", organiser="", registration_url="", poster="",
            status="published", pinned=0)
db.create_event(**{**BASE, "title": ELECTION, "category": "Other", "all_day": 1, "venue_text": "Plaza Siswa",
                   "start_at": "2026-12-10T00:00", "end_at": "2026-12-26T23:59",
                   "description": "Date: 10 December 2026 (Thursday) to 26 December\nTime: 10.00 AM – 3.00 PM"})
db.create_event(**{**BASE, "title": "Industry Career Fair", "category": "Career",
                   "start_at": "2026-12-16T10:00", "end_at": "2026-12-16T16:00", "description": "Meet employers."})


# ── fake LLM ─────────────────────────────────────────────────────────────
class FakeLLM:
    """Records prompts; answers the rewrite prompt with self.rewrite, anything else with a canned answer."""

    def __init__(self):
        self.prompts, self.rewrite = [], None
        self.runnable = RunnableLambda(self._call)

    def _call(self, prompt_value):
        text = prompt_value.to_string()
        self.prompts.append(text)
        if "rewrite the question as a standalone" in text:
            return AIMessage(content=self.rewrite or "")
        return AIMessage(content="FAKE ANSWER")

    def rewrite_prompt(self):
        return next((p for p in reversed(self.prompts) if "rewrite the question as a standalone" in p), "")

    def answer_prompt(self):
        return next((p for p in reversed(self.prompts) if "official MMU AI Campus Assistant" in p), "")


from core.vector_store import get_vector_db  # noqa: E402
from locations import list_locations  # noqa: E402

fake = FakeLLM()
pipeline = build_chat_pipeline(get_vector_db(), list_locations, llm=fake.runnable)


def run(question, history, rewrite=None):
    fake.rewrite = rewrite
    return answer_stream(pipeline, question, history, log=False).result()


def labels(result):
    return [d.metadata.get("source_label") for d in result["context"]]


def has_events(result):
    return "Campus Events" in labels(result)


Q1, A1 = "Any events this week?", "This week there is the MMU SRC Election 2026 – Faculty Level Election Day."
Q3, A3 = "do you know the library office hour?", "The Siti Hasmah Digital Library opens 8.30 am – 10.00 pm on weekdays."
EVENT_HISTORY = [HumanMessage(Q1), AIMessage(A1, response_metadata={"campus_events": True})]
LIBRARY_HISTORY = [HumanMessage(Q3), AIMessage(A3, response_metadata={"campus_events": False})]

# ── 1. today's date reaches both prompts ─────────────────────────────────
label = today_label()
check("today_label names today and tomorrow",
      "Sunday, 13 December 2026" in label and "Monday, 14 December 2026" in label and "Asia/Kuala_Lumpur" in label,
      label)
check("rewrite prompt takes {today}", "today" in CONTEXTUALIZE_PROMPT.input_variables)
check("answer prompt takes {today}", "today" in ANSWER_PROMPT.input_variables)

# ── 2. Q1 -> Q2: event follow-up keeps the calendar ──────────────────────
r = run(Q1, [])
check("Q1 'Any events this week?' gets the calendar first", labels(r)[:1] == ["Campus Events"], labels(r))
check("Q1 is remembered as an events answer", memory_message("x", r).response_metadata["campus_events"] is True)

REWRITE_Q2 = "Does the MMU SRC Election 2026 Faculty Level Election Day have a specific time?"
r = run("does this event have spcific time?", EVENT_HISTORY, rewrite=REWRITE_Q2)
check("Q2 follow-up (rewrite has no 'event') still gets the calendar", has_events(r), labels(r))
check("Q2: the calendar passage lists the election", ELECTION[:30] in (r["context"][0].page_content if r["context"] else ""))
check("Q2: the calendar gives the multi-day end date",
      "until Saturday, 26 December 2026" in (r["context"][0].page_content if r["context"] else ""))
check("Q2: the answer prompt carries today's date", "Sunday, 13 December 2026" in fake.answer_prompt())

r = run("what time does it start?", EVENT_HISTORY,
        rewrite="What time does the Faculty Level Election start?")
check("pronoun follow-up after an events answer gets the calendar", has_events(r), labels(r))
r = run("what time?", EVENT_HISTORY, rewrite="What time is it held?")
check("bare 'what time?' after an events answer gets the calendar", has_events(r), labels(r))
plain_history = [HumanMessage(Q1), AIMessage(A1)]  # no flag: falls back to the previous question
r = run("does this event have spcific time?", plain_history, rewrite="Does it have a specific time?")
check("follow-up works for a history without the flag", has_events(r), labels(r))

# ── 3. Q3 -> Q4: relative date resolved, facilities PDF retrieved ────────
r = run(Q3, [])
check("Q3 retrieves the facilities hours PDF",
      any("Facilities open hour" in (lb or "") for lb in labels(r)), labels(r))
check("Q3 is remembered as a non-events answer", memory_message("x", r).response_metadata["campus_events"] is False)

REWRITE_Q4 = "Is the Siti Hasmah Digital Library open on Monday, 14 December 2026?"
r = run("open tmr?", LIBRARY_HISTORY, rewrite=REWRITE_Q4)
prompt = fake.rewrite_prompt()
check("Q4: the rewrite prompt tells the model today's date",
      "Sunday, 13 December 2026" in prompt and "Monday, 14 December 2026" in prompt, prompt[:200])
check("Q4: the rewrite prompt sees the library question in the history", Q3 in prompt)
check("Q4: rewrite contains the weekday and date", "Monday" in REWRITE_Q4 and "14 December 2026" in REWRITE_Q4)
check("Q4: facilities hours PDF retrieved for the rewrite",
      any("Facilities open hour" in (lb or "") for lb in labels(r)), labels(r))
check("Q4: no events passage", not has_events(r), labels(r))
check("Q4: answer prompt carries today and tomorrow",
      "Sunday, 13 December 2026" in fake.answer_prompt() and "Monday, 14 December 2026" in fake.answer_prompt())
check("Q4: answer prompt has the trimester/break rule", "for EACH period" in fake.answer_prompt())

# ── 4. naming an event routes to the calendar ────────────────────────────
r = run("What time is the Faculty Level Election Day?", [])
check("'What time is the Faculty Level Election Day?' gets the calendar", has_events(r), labels(r))
first = r["context"][0].page_content if r["context"] else ""
check("... with the election listed first", "1. " + ELECTION[:30] in first, first[:300])
upcoming = db.upcoming_events()
check("named_events: 'Industry Career Fair' found",
      [e["title"] for e in named_events("When is the Industry Career Fair?", upcoming)] == ["Industry Career Fair"])
check("named_events: one shared word is not a match",
      named_events("How many credit hours is a faculty elective?", upcoming) == [])
d = events_document("When is the Industry Career Fair?")
check("named event outside a category filter is still listed", d is not None and "Industry Career Fair" in d.page_content)

# ── 5. non-event follow-ups don't get the calendar ───────────────────────
NON_EVENT_FOLLOW_UPS = [
    (LIBRARY_HISTORY, "is it free?", "Is the Siti Hasmah Digital Library free to use?"),
    (LIBRARY_HISTORY, "what about saturday?", "What are the Siti Hasmah Digital Library hours on Saturday?"),
    (LIBRARY_HISTORY, "what time does it close?", "What time does the Siti Hasmah Digital Library close?"),
    (EVENT_HISTORY, "what about library hours?", "What are the library opening hours?"),
    (EVENT_HISTORY, "Who is the dean of FIST?", "Who is the dean of FIST?"),
    (EVENT_HISTORY, "How do I appeal my exam result?", "How do I appeal my exam result?"),
]
for history, q, rw in NON_EVENT_FOLLOW_UPS:
    r = run(q, history, rewrite=rw)
    after = "events" if history is EVENT_HISTORY else "library"
    check(f"no calendar for '{q}' after the {after} answer", not has_events(r), labels(r))

# ── 6. follow-up detector ────────────────────────────────────────────────
for q in ["does this event have spcific time?", "is it free?", "what time?", "venue?", "how do I register?",
          "when does the talk start?"]:
    check(f"is_follow_up: {q}", is_follow_up(q))
for q in ["what about library hours?", "Who is the dean of FIST?", "How do I appeal my exam result?",
          "Where is the Finance office?"]:
    check(f"not is_follow_up: {q}", not is_follow_up(q))

# ── 7. admin data check ──────────────────────────────────────────────────
W = db.description_warnings
w = W({"start_at": "2026-12-13T09:00", "end_at": "2026-12-13T12:00", "all_day": 0,
       "description": "Join us on 10 Dec in DTC."})
check("warning: description 10 Dec vs event 13 Dec",
      len(w) == 1 and "mentions 10 Dec" in w[0] and "event date is 13 Dec" in w[0], w)
check("no warning when the description date is inside the event",
      W({"start_at": "2026-12-10T00:00", "end_at": "2026-12-26T23:59", "all_day": 0,
         "description": "Date: 10 December 2026 (Thursday) to 26 December"}) == [])
w = W({"start_at": "2026-12-10T00:00", "end_at": "2026-12-26T23:59", "all_day": 1,
       "description": "Time: 10.00 AM – 3.00 PM"})
check("warning: all-day event with a time in the description", len(w) == 1 and "All day" in w[0], w)
check("'step 3 may help' is not read as 3 May",
      W({"start_at": "2026-12-13T09:00", "end_at": "2026-12-13T12:00", "all_day": 0,
         "description": "Step 3 may help you."}) == [])
w = W({"start_at": "2026-12-13T09:00", "end_at": "2026-12-13T12:00", "all_day": 0,
       "description": "Registration closes 05/12/2026; event on December 13th."})
check("numeric d/m/y date checked, 'December 13th' accepted", len(w) == 1 and "5 Dec" in w[0], w)

db.set_now(None)
print("\nALL FOLLOW-UP CHECKS PASSED" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
