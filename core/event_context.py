"""
Assistant integration for campus events.

Events expire, so they are NOT in the vector store: when a question is about
events/activities this module reads the database directly and returns ONE
structured passage tagged "Campus Events", with today's date in it. Only
published events that have not ended are ever listed, so a past event can
never be presented as upcoming.

Routing (wants_events) sees the raw message and its rewrite, event titles, and
whether the previous answer used the calendar, so follow-ups keep it.
"""

import datetime as dt
import re

from langchain_core.documents import Document

from core import config, events_db as db

# Wording that means "event" on its own.
_STRONG = re.compile(
    r"\b(events?|what'?s on|what is on|career fairs?|job fairs?|seminars?|webinars?|hackathons?|hack ?night|"
    r"showcase|cv clinic|open day|convocation ceremony)\b", re.I)
# Generic words ("happening", "activities", "talks", "sports"...) that only mean
# "event" together with event context: a time word, "on campus" or "upcoming".
# Without that they are ordinary words: "What is happening to my result...",
# "activities count for co-curriculum credits", "MPU credit for sports activities".
_GENERIC = re.compile(
    r"\b(happening|going on|activit(?:y|ies)|talks?|workshops?|fairs?|competitions?|tournaments?|"
    r"sports?|futsal|clubs?|societ(?:y|ies)|campus life)\b", re.I)
_CONTEXT = re.compile(
    r"\b(today|tonight|tomorrow|this week|next week|this weekend|next weekend|this month|next month|"
    r"upcoming|coming up|soon|on campus|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)
# Facility-hours and academic-rule wording: a generic word next to these is not an
# event question ("Is the sports complex open on Saturday?").
_NOT_EVENT = re.compile(
    r"\b(open|opens|opening|close|closes|closing|closed|hours|credits?|count|counts|result|results|"
    r"grade|grades|exam|exams|fee|fees)\b", re.I)

_CATEGORY_WORDS = [
    ("Career", r"career|job|internship|cv|interview"),
    ("Sports", r"sports?|futsal|football|tournament|cup|badminton|basketball"),
    ("Academic Talk", r"talks?|seminars?|webinars?|lectures?|academic|showcase|research"),
    ("Clubs & Societies", r"clubs?|societ(?:y|ies)|hack ?night"),
    ("Faculty", r"faculty"),
]
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
           "october", "november", "december"]
_MAX_LISTED = 8


def is_event_question(text):
    """True for questions about campus events. See _STRONG/_GENERIC/_CONTEXT/_NOT_EVENT."""
    text = text or ""
    if _STRONG.search(text):
        return True
    return bool(_GENERIC.search(text) and _CONTEXT.search(text) and not _NOT_EVENT.search(text))


# ── follow-ups and event titles ───────────────────────────────────────────
# A message that leans on the previous turn: "does this event have a time?",
# "is it free?", "where is that?", "how do I register?".
_REFERS_BACK = re.compile(
    r"\b(this|that|these|those|it|its|it'?s|they|them|their|the (?:event|talk|fair|election|competition|"
    r"programme|program|session|workshop|one)s?)\b", re.I)
# Short follow-ups that ask about an event's details without a pronoun: "what time?", "venue?".
_EVENT_DETAIL = frozenset(
    "time times timing when start starts starting end ends ending venue where register registration signup sign "
    "up link free ticket tickets price cost date dates organiser organizer details detail info".split())
# Words that carry no topic: "what time?", "how do i register?", "and the venue?".
_FILLER = frozenset(
    "what whats is are was the a an do does did how can could i we to and or about any there for me "
    "please pls exactly specific spcific more".split())
_SHORT_WORDS = 6
# Title words that say nothing about WHICH event it is.
_TITLE_NOISE = frozenset(
    "mmu multimedia university melaka cyberjaya campus the and for of a an in on at to with new day days "
    "event events announcement programme program session week".split())
_MIN_TITLE_WORDS = 2
_TITLE_COVERAGE = 0.6
_TITLE_STRONG_HITS = 3


def is_follow_up(text):
    """True if `text` reads as a follow-up to the previous turn rather than a new topic."""
    text = (text or "").strip()
    if _REFERS_BACK.search(text):
        return True
    # A short question made only of event-detail words ("what time?", "venue?") —
    # but not one that names a new subject ("what about library hours?").
    words = [w for w in re.findall(r"[a-z']+", text.lower()) if w not in _FILLER]
    return 0 < len(words) <= _SHORT_WORDS and all(w in _EVENT_DETAIL for w in words)


def previous_turn_used_events(history):
    """
    True if the last answer in `history` was grounded in the Campus Events passage.
    The chat stores that on the AIMessage (response_metadata["campus_events"]); for a
    history without the flag, the previous user message being an event question counts.
    """
    for msg in reversed(history or []):
        kind = getattr(msg, "type", None)
        if kind == "ai":
            flag = (getattr(msg, "response_metadata", None) or {}).get("campus_events")
            if flag is not None:
                return bool(flag)
        elif kind == "human":
            return is_event_question(getattr(msg, "content", "") or "")
    return False


def _title_words(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if w not in _TITLE_NOISE and len(w) > 1 and not re.fullmatch(r"(19|20)\d\d", w)}


def named_events(text, events):
    """
    The events in `events` whose title the text names: at least _TITLE_STRONG_HITS
    distinctive title words, or two that make up most of a short title. Long titles
    ("MMU SRC Election 2026 – Faculty Level Election Day (FAC-MU MAHAMIRU)") are
    named by a few of their words, so coverage alone would be too strict.
    """
    words = _title_words(text)
    found = []
    for e in events:
        title = _title_words(e["title"])
        hits = len(title & words)
        if hits >= _TITLE_STRONG_HITS or (hits >= _MIN_TITLE_WORDS and hits / len(title) >= _TITLE_COVERAGE):
            found.append(e)
    return found


def wants_events(query, raw=None, history=None, upcoming=None):
    """
    Routing decision: should the Campus Events passage be included?

    Yes if the raw user message OR the rewritten query is an event question, if
    either names an upcoming event by title, or if the previous answer used the
    calendar and the new message is a follow-up ("does this event have a time?" —
    whose rewrite names the event but no longer says "event").
    """
    texts = [t for t in (raw, query) if t]
    if any(is_event_question(t) for t in texts):
        return True
    if upcoming and any(named_events(t, upcoming) for t in texts):
        return True
    return bool(raw and history and is_follow_up(raw) and previous_turn_used_events(history))


def _category(text):
    for name, pattern in _CATEGORY_WORDS:
        if re.search(rf"\b({pattern})\b", text, re.I):
            return name
    return None


def parse_range(text, at):
    """(start, end, label) for the date range the question asks about, or None."""
    t = text.lower()
    day = at.replace(hour=0, minute=0, second=0)
    one = dt.timedelta(days=1)
    if "tomorrow" in t:
        return day + one, day + 2 * one, "tomorrow"
    if re.search(r"\b(today|tonight)\b", t):
        return day, day + one, "today"
    if "this weekend" in t:
        sat = db.week_bounds(at)[0] + dt.timedelta(days=5)
        return sat, sat + 2 * one, "this weekend"
    if "next week" in t:
        s, e = db.week_bounds(at)
        return s + 7 * one, e + 7 * one, "next week"
    if "this week" in t:
        s, e = db.week_bounds(at)
        return s, e, "this week"
    if "next month" in t:
        s, e = db.month_bounds(at)
        return e, db.month_bounds(e)[1], "next month"
    if "this month" in t:
        s, e = db.month_bounds(at)
        return s, e, "this month"
    for name in _MONTHS:  # "20 nov", "20 november", "november 20"
        short = name[:3]
        m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{name}|{short})\b|\b(?:{name}|{short})\s+(\d{{1,2}})\b", t)
        if m:
            d, month = int(m.group(1) or m.group(2)), _MONTHS.index(name) + 1
            try:
                target = dt.datetime(at.year if (month, d) >= (at.month, at.day) else at.year + 1, month, d)
            except ValueError:
                continue
            return target, target + one, f"{d} {name.title()}"
    for i, name in enumerate(_WEEKDAYS):
        if re.search(rf"\b{name}\b", t):
            target = day + dt.timedelta(days=(i - at.weekday()) % 7)
            return target, target + one, f"{name.title()} {target.day} {target.strftime('%B')}"
    return None


def _describe(event, at):
    when = db.format_date(event)
    start, end = db.parse(event["start_at"]), db.parse(event["end_at"])
    if end.date() != start.date():
        when += f" until {end.strftime('%A')}, {end.day} {end.strftime('%B %Y')}"
    parts = [f"{event['title']} — {when}, {db.format_time(event)} ({db.countdown_label(event, at)}).",
             f"Category: {event['category']}."]
    if event["venue_text"]:
        parts.append(f"Venue: {event['venue_text']}.")
    if event["organiser"]:
        parts.append(f"Organiser: {event['organiser']}.")
    if event["registration_url"]:
        parts.append(f"Register: {event['registration_url']}")
    if event["description"]:
        parts.append(f"Details: {event['description']}")
    return " ".join(parts)


def events_document(question, at=None, raw=None, history=None):
    """
    The 'Campus Events' passage, or None when the message isn't about events.

    question  the (rewritten, English) search query
    raw       the user's own message, when it differs (follow-ups, translations)
    history   the chat history, for "previous answer used the calendar" follow-ups
    """
    db.init_db()
    at = at or db.now()
    upcoming = db.upcoming_events(at)
    if not wants_events(question, raw, history, upcoming):
        return None
    texts = [t for t in (question, raw) if t]
    span = next((r for r in (parse_range(t, at) for t in texts) if r), None)
    category = next((c for c in map(_category, texts) if c), None)
    named = [e for t in texts for e in named_events(t, upcoming)]
    named = list({e["id"]: e for e in named}.values())
    if named:
        category = None  # "What time is the Faculty Level Election Day?" — not a category filter

    matches = [e for e in upcoming if (not category or e["category"] == category)]
    if span:
        in_range = [e for e in matches if db.overlaps(e, span[0], span[1])]
        scope = span[2]
    else:
        in_range, scope = matches, "the coming weeks"
    outside = [e for e in matches if e not in in_range] if span else []
    # Events the question names always make the list (first), wherever they fall.
    in_range = [e for e in named if e in in_range] + [e for e in in_range if e not in named]
    outside = ([e for e in named if e in outside] + [e for e in outside if e not in named])[:3]

    head = (f"Today is {at.strftime('%A')}, {at.day} {at.strftime('%B %Y')} (Malaysia time). "
            f"Campus events calendar — UPCOMING published events for {scope}"
            + (f", category {category}" if category else "") + ". Past events are never listed.")
    lines = [head]
    if in_range:
        lines += [f"{i}. {_describe(e, at)}" for i, e in enumerate(in_range[:_MAX_LISTED], 1)]
    else:
        lines.append(f"No upcoming published events were found for {scope}"
                     + (f" in category {category}" if category else "") + ".")
    if outside:
        lines.append("Next upcoming events OUTSIDE the requested range (say so if you mention them):")
        lines += [f"- {_describe(e, at)}" for e in outside]

    return Document(
        page_content="\n".join(lines),
        metadata={"type": "event", "source_file": "Campus Events", "page": "N/A"},
    )
