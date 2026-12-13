"""
Unit tests for question routing: event detection, when a named place is pinned /
gets a location card, and the retriever's handling of both.

    python eval/check_routing.py

No Gemini calls. The retriever part uses the local vector index.
"""

import os
import sys

sys.path.insert(0, os.getcwd())

from core import locations_repo  # noqa: E402
from core.event_context import is_event_question  # noqa: E402
from core.location_lookup import find_matching_location, location_use  # noqa: E402

failures = []


def check(name, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        failures.append(name)


# ── 1. event detection ───────────────────────────────────────────────────
NOT_EVENTS = [  # reviewer's verified false positives
    "What is happening to my result if I miss the exam?",
    "What extracurricular activities count for co-curriculum credits?",
    "Can I get MPU credit for sports activities?",
    "Is the sports complex open on Saturday?",
    # neighbours of the same shape
    "Where is the Mechanical Workshop?",
    "Which clubs can I join?",
    "How many credit hours are the co-curricular activities worth?",
]
EVENTS = [  # eval/goldset_events.json + other true positives
    "Any events this week?",
    "Are there any career events coming up?",
    "What's happening on Friday?",
    "Any sports events today?",
    "What's happening on campus this weekend?",
    "Upcoming career fairs?",
    "Are there any talks tomorrow?",
    "Any sports tournaments next week?",
    "Is there a seminar on AI?",
]
for q in NOT_EVENTS:
    check(f"not an event question: {q}", not is_event_question(q))
for q in EVENTS:
    check(f"event question: {q}", is_event_question(q))

# ── 2. location pin / card ───────────────────────────────────────────────
locs = locations_repo.all_locations()


def use(q):
    return location_use(q, find_matching_location(q, locs))


NO_PIN = [  # reviewer's verified false positives: the place is only mentioned
    "What are the admission requirements for a degree?",
    "Who is the FIST dean?",
    "Can I bring my phone into the exam hall?",
]
CARD = {  # where-is questions and bare names/codes -> pinned + card
    "Where is SSC?": "Student Services Centre (SSC)",
    "Where is MNCR1001?": "FIST Unix Lab",
    "How do I get to the FIST Unix Lab?": "FIST Unix Lab",
    "MNCR1001": "FIST Unix Lab",
    "SSC?": "Student Services Centre (SSC)",
    "Which floor is the FIST Unix Lab on?": "FIST Unix Lab",
    "SSC di mana?": "Student Services Centre (SSC)",
    "SSC在哪里？": "Student Services Centre (SSC)",
    "Exam hall 怎么去?": "Exam Hall",
}
CONTEXT = [  # hours / contact: the record is used as context, no card
    "When does Finance open?",
    "What time does the library close?",
    "What is the phone number of SSC?",
]
for q in NO_PIN:
    check(f"place only mentioned -> not pinned, no card: {q}", use(q) is None, use(q))
for q, name in CARD.items():
    m = find_matching_location(q, locs)
    check(f"location question -> card for {name}: {q}", use(q) == "card" and m and m["name"] == name,
          f"{use(q)} / {m and m['name']}")
for q in CONTEXT:
    check(f"hours/contact -> context only: {q}", use(q) == "context", use(q))

# ── 3. the retriever end to end (local index, no LLM) ────────────────────
from core.retrieval import Retriever  # noqa: E402
from core.vector_store import get_vector_db  # noqa: E402
from locations import list_locations, location_card_from_context  # noqa: E402

retriever = Retriever(get_vector_db(), list_locations)


def labels(docs):
    return [d.metadata.get("source_label") for d in docs]


for q in NOT_EVENTS[:4]:
    docs = retriever.retrieve(q)
    check(f"retriever: no events passage for {q}", "Campus Events" not in labels(docs), labels(docs))

docs = retriever.retrieve("Any events this week?")
check("retriever: an event question gets the calendar first", labels(docs)[:1] == ["Campus Events"], labels(docs))
docs = retriever.retrieve("Are there any seminars about scholarships this week?")
check("retriever: event routing never drops document retrieval",
      labels(docs)[:1] == ["Campus Events"] and len(docs) > 1, labels(docs))

for q in NO_PIN:
    card = location_card_from_context(retriever.retrieve(q))
    check(f"retriever: no location card for {q}", card is None, card and card["name"])
for q in ["Where is SSC?", "Where is MNCR1001?", "How do I get to the FIST Unix Lab?"]:
    card = location_card_from_context(retriever.retrieve(q))
    check(f"retriever: location card for {q}", card is not None and card["name"] == CARD[q], card and card["name"])
docs = retriever.retrieve("When does Finance open?")
check("retriever: hours question uses the Finance record as context, without a card",
      any(d.metadata.get("name") == "Finance Division" for d in docs) and location_card_from_context(docs) is None)

print("\nALL ROUTING CHECKS PASSED" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
