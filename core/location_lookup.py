"""
Exact/alias/room-code lookup over the structured location records.

Why this exists: short alphanumeric codes like "MNCR1001" carry almost no
semantic meaning, so embedding similarity is unreliable for them. A plain
string match against the structured records (the source of truth) is cheap,
deterministic, and never wrong when a code actually exists.

Matching is on TOKEN boundaries: a candidate (id, name, alias or room code)
matches only if its tokens appear as a contiguous run of whole tokens in the
query. "class schedule" therefore does NOT match "SSC", and "Where is
BR 1024" still matches "BR1024". Identifiers shorter than 3 characters are
ignored — "IO", "ML" would fire on ordinary words.

This runs BEFORE semantic retrieval (core/retrieval.py); semantic search still
handles free-text navigation questions ("where do I pay my fees").
"""

import re

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_MAX_QUERY_RUN = 6  # longest run of query tokens joined when comparing to a candidate


def _tokens(text):
    return _TOKEN_RE.findall((text or "").lower())


def _query_runs(tokens):
    """Every contiguous run of up to _MAX_QUERY_RUN tokens, joined without spaces."""
    runs = set()
    for i in range(len(tokens)):
        joined = ""
        for tok in tokens[i : i + _MAX_QUERY_RUN]:
            joined += tok
            runs.add(joined)
    return runs


def _best_match(query, locations):
    """(record, the candidate string that matched) or (None, "")."""
    if not query or not locations:
        return None, ""
    runs = _query_runs(_tokens(query))
    best, best_cand, best_len = None, "", 0
    for rec in locations:
        candidates = [rec.get("id", ""), rec.get("code", ""), rec.get("name", "")] + list(rec.get("aliases", []) or [])
        for cand in candidates:
            norm = "".join(_tokens(cand))
            if len(norm) < 3:
                continue
            if norm in runs and len(norm) > best_len:
                best, best_cand, best_len = rec, cand, len(norm)
    return best, best_cand


def find_matching_location(query, locations):
    """Return the best-matching location record for `query`, or None.
    Longer identifying strings win, so a specific name beats a generic alias."""
    return _best_match(query, locations)[0]


# ── intent: does the question ask WHERE a place is? ──────────────────────
# Mentioning a place is not asking for it: "What are the admission requirements"
# names the Admission Office, "Can I bring my phone into the exam hall?" names the
# Exam Hall. Only these phrasings (English, Malay, Chinese) ask for the location.
_LOCATION_INTENT = re.compile(
    r"\b(where|whereabouts|how (?:do|can|should) i (?:get|go)|how to (?:get|go)|get to|way to|"
    r"which (?:floor|level|building|block|room)|what (?:floor|level|building|block)|located|location of|"
    r"directions?|navigate|di ?mana|ke mana|bagaimana (?:nak |hendak )?(?:pergi|ke)|aras berapa|"
    r"tingkat berapa|bangunan mana)\b"
    r"|在哪|在那|怎么去|怎么走|如何去|几楼|哪一楼|哪栋|哪个楼|位置",
    re.I)
# Hours/contact questions may use the record as context, but get no card.
_DETAIL_INTENT = re.compile(
    r"\b(open|opens|opening|close|closes|closing|hours|contact|phone (?:number|no)|telephone|email|e-mail|"
    r"reach them|nombor telefon|buka|tutup|waktu operasi)\b|几点|开放|营业|电话|联系",
    re.I)
# Words that may surround a bare place name without changing what is asked ("SSC?",
# "the FIST Unix Lab please").
_FILLER = {"the", "a", "an", "is", "at", "mmu", "please", "pls", "room", "lab", "hall", "office", "melaka",
           "campus", "what", "about", "info", "information", "on"}


def has_location_intent(query):
    return bool(_LOCATION_INTENT.search(query or ""))


def _is_bare_place(query, matched):
    """True when the question is essentially just the place name or code."""
    rest = [t for t in _tokens(query) if t not in set(_tokens(matched)) and t not in _FILLER]
    return len(rest) == 0


def location_use(query, match):
    """
    How a matched place may be used for this question:
      "card"     pin it and show its card (where is / how do I get to / just the name)
      "context"  pin it as context only (opening hours, contact)
      None       do not pin it (the place is only mentioned) — or nothing matched
    """
    if not match:
        return None
    if has_location_intent(query) or _is_bare_place(query, _best_match(query, [match])[1]):
        return "card"
    if _DETAIL_INTENT.search(query or ""):
        return "context"
    return None
