"""
Behaviour checks for the product-polish work (auth, privacy, rate limit, storage
migration, insights, Sources deep links, Places, assistant page).

    python eval/check_product.py            # no API calls
    python eval/check_product.py --llm      # also asks the assistant 3 real questions
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import warnings

warnings.filterwarnings("ignore")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp()
os.environ["APP_DB_PATH"] = os.path.join(TMP, "app.db")          # isolated database for every check
os.environ["EVENT_POSTERS_DIR"] = os.path.join(TMP, "posters")

from streamlit.testing.v1 import AppTest  # noqa: E402
from core import admin_auth, config, db, insights, query_log, rate_limit  # noqa: E402

# The throw-away database must start empty: do not migrate the real JSON files into it.
config.QUERY_LOG_PATH = os.path.join(TMP, "no_query_log.jsonl")
config.LEGACY_LOCATIONS_JSON = os.path.join(TMP, "no_locations.json")
config.LEGACY_ANNOUNCEMENTS_JSON = os.path.join(TMP, "no_announcements.json")

failures = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def page(name):
    os.environ["SMOKE_PAGE"] = name
    return AppTest.from_file("eval/_page_harness.py", default_timeout=180)


def text(at):
    labels = [getattr(el, "label", "") or "" for el in at.main]
    return " ".join([m.value for m in at.markdown] + [c.value for c in at.caption] + labels)


# ── admin auth ───────────────────────────────────────────────────────────
k, t0 = "client-a", 1000.0
check("correct password accepted", admin_auth.attempt("pw", "pw", k, t0)[0])
for i in range(4):
    ok, msg = admin_auth.attempt("bad", "pw", k, t0 + i)
check("4 wrong passwords: still not locked", admin_auth.seconds_locked(k, t0 + 5) == 0 and "left" in msg, msg)
ok, msg = admin_auth.attempt("bad", "pw", k, t0 + 6)
check("5th wrong password locks the client", not ok and admin_auth.seconds_locked(k, t0 + 7) > 0, msg)
check("correct password is refused while locked", not admin_auth.attempt("pw", "pw", k, t0 + 8)[0])
check("lock ends after 5 minutes", admin_auth.seconds_locked(k, t0 + 6 + admin_auth.LOCKOUT_SECONDS + 1) == 0
      and admin_auth.attempt("pw", "pw", k, t0 + 6 + admin_auth.LOCKOUT_SECONDS + 2)[0])
check("other clients are not affected", admin_auth.attempt("pw", "pw", "client-b", t0 + 8)[0])
check("idle timeout after 30 min", admin_auth.session_expired(t0, t0 + 31 * 60) and not admin_auth.session_expired(t0, t0 + 29 * 60))
check("constant-time compare handles non-ASCII", admin_auth.passwords_match("pässwörd", "pässwörd") and not admin_auth.passwords_match("a", "b"))

# ── privacy: scrubbing + retention ───────────────────────────────────────
raw = "my id 1211103456 and 012-345 6789, +60123456789, where is MNCR1001 in 2026?"
clean = query_log.scrub(raw)
check("student ID and phone numbers are masked", "1211103456" not in clean and "345 6789" not in clean and "[ID]" in clean and clean.count("[PHONE]") == 2, clean)
check("room codes and years survive", "MNCR1001" in clean and "2026" in clean)
lid = query_log.log_interaction(raw, "reply 1211103456", ["Campus Directory"], "2026-11-10T10:00:00", language="en")
row = next(r for r in query_log.load_all() if r["id"] == lid)
check("stored question/answer are scrubbed", "1211103456" not in row["question"] + row["answer"])
query_log.record_feedback(lid, "up")
check("feedback is stored", next(r for r in query_log.load_all() if r["id"] == lid)["feedback"] == "up")
old = query_log.log_interaction("ancient question", "a", [], "2020-01-01T00:00:00")
db._ready_for = None
db.ensure_ready()
check("retention purges rows older than the limit", all(r["id"] != old for r in query_log.load_all()))
check("recent rows are kept", any(r["id"] == lid for r in query_log.load_all()))

# ── rate limit ───────────────────────────────────────────────────────────
store = {}
allowed = [rate_limit.try_acquire(store, now=100.0 + i)[0] for i in range(config.CHAT_RATE_LIMIT_MAX + 3)]
check(f"{config.CHAT_RATE_LIMIT_MAX} questions allowed, the rest refused", allowed.count(True) == config.CHAT_RATE_LIMIT_MAX and allowed[-1] is False)
check("allowed again after the window", rate_limit.try_acquire(store, now=100.0 + config.CHAT_RATE_LIMIT_WINDOW_SECONDS + 30)[0])

# shared limits (SQLite): a page refresh = a brand-new session dict, which must NOT reset them
saved = (config.CHAT_DAILY_GLOBAL_MAX, config.CHAT_IP_RATE_LIMIT_MAX, config.CHAT_RATE_LIMIT_MAX)
config.CHAT_RATE_LIMIT_MAX, config.CHAT_IP_RATE_LIMIT_MAX, config.CHAT_DAILY_GLOBAL_MAX = 100, 3, 1000
T0 = 1_800_000_000.0  # a fixed instant, so the "day" is stable
ip_results = [rate_limit.acquire({}, ip="203.0.113.7", now=T0 + i).allowed for i in range(5)]  # new session each time
check("per-IP limit survives page refreshes (3 allowed from one IP, then refused)", ip_results == [True, True, True, False, False], ip_results)
d = rate_limit.acquire({}, ip="203.0.113.7", now=T0 + 5)
check("per-IP refusal says why and how long to wait", d.reason == "ip" and 0 < d.wait <= config.CHAT_IP_RATE_LIMIT_WINDOW_SECONDS and "network" in rate_limit.message(d))
check("another IP is not affected", rate_limit.acquire({}, ip="198.51.100.9", now=T0 + 6).allowed)
check("same IP allowed again after its window", rate_limit.acquire({}, ip="203.0.113.7", now=T0 + config.CHAT_IP_RATE_LIMIT_WINDOW_SECONDS + 10).allowed)
conn = db.connect()
raw_ip_stored = conn.execute("SELECT COUNT(*) FROM usage_log WHERE ip_hash LIKE '%203.0.113%'").fetchone()[0]
conn.close()
check("the raw IP is never stored (salted hash only)", raw_ip_stored == 0)
from unittest.mock import MagicMock  # noqa: E402
check("a non-string IP (test runtimes return a mock) is treated as unknown, not a crash",
      rate_limit.acquire({}, ip=MagicMock(), now=T0 + 20).allowed)

config.CHAT_IP_RATE_LIMIT_MAX = 1000
used = rate_limit.usage_today(now=T0 + 700)["total"]
config.CHAT_DAILY_GLOBAL_MAX = used + 2
daily = [rate_limit.acquire({}, ip=None, now=T0 + 700 + i) for i in range(4)]  # no IP (localhost): still capped
check("global daily cap applies across sessions and without an IP", [x.allowed for x in daily] == [True, True, False, False], [x.allowed for x in daily])
check("daily refusal waits until midnight and says 'tomorrow'", daily[-1].reason == "daily" and daily[-1].wait > 0 and "tomorrow" in rate_limit.message(daily[-1]))
check("usage_today counts today's requests by kind", rate_limit.usage_today(now=T0 + 800)["total"] == config.CHAT_DAILY_GLOBAL_MAX)
check("next day starts from zero", rate_limit.acquire({}, now=T0 + 86400 * 1.5).allowed)
later = T0 + 86400 * 3  # 72 h after the first rows, beyond the 48 h retention
rate_limit.acquire({}, now=later)
conn = db.connect()
oldest = conn.execute("SELECT MIN(ts) FROM usage_log").fetchone()[0]
conn.close()
check("usage rows older than the retention are purged", oldest >= later - config.USAGE_LOG_RETENTION_HOURS * 3600, oldest)
sess = {}
config.CHAT_RATE_LIMIT_MAX = 2
s_res = [rate_limit.acquire(sess, now=T0 + 86400 * 2 + i).reason for i in range(3)]
check("per-session limit still applies first", s_res == ["", "", "session"], s_res)
config.CHAT_DAILY_GLOBAL_MAX, config.CHAT_IP_RATE_LIMIT_MAX, config.CHAT_RATE_LIMIT_MAX = saved

# ── JSON -> SQLite migration (isolated process, isolated paths) ──────────
mig = os.path.join(TMP, "mig")
os.makedirs(os.path.join(mig, "loc"))
os.makedirs(os.path.join(mig, "ann"))
json.dump([{"id": "x1", "code": "X1", "name": "Test Room", "aliases": ["TR"], "category": "Lab", "building": "B", "floor": "L1"}],
          open(os.path.join(mig, "loc", "locations.json"), "w", encoding="utf-8"))
with open(os.path.join(mig, "data_query_log.jsonl"), "w", encoding="utf-8") as f:
    f.write(json.dumps({"id": "q1", "timestamp": "2099-01-01T00:00:00", "question": "hello", "answer": "hi", "intent": "chitchat",
                        "sources": [], "feedback": "down", "input_mode": "voice", "voice_edited": True}) + "\n")
os.makedirs(os.path.join(mig, "data"))
os.replace(os.path.join(mig, "data_query_log.jsonl"), os.path.join(mig, "data", "query_log.jsonl"))
env = {**os.environ, "APP_DB_PATH": os.path.join(mig, "app.db"), "DATA_DIR": os.path.join(mig, "data"),
       "LOCATION_IMAGES_DIR": os.path.join(mig, "loc"), "EVENT_POSTERS_DIR": os.path.join(mig, "ann")}
code = ("from core import db, locations_repo as l, query_log as q\n"
        "db.ensure_ready(); db._ready_for=None; db.ensure_ready()\n"   # run twice: must not duplicate
        "print(len(l.all_locations()), l.get('x1')['aliases'], len(q.load_all()), q.load_all()[0]['feedback'], q.load_all()[0]['voice_edited'])\n")
out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=ROOT).stdout.strip().splitlines()[-1]
check("migration: 1 location, aliases kept, 1 log row, feedback+voice flags kept, no duplicates on rerun", out == "1 ['TR'] 1 down True", out)

# ── insights ─────────────────────────────────────────────────────────────
for i in range(3):
    query_log.log_interaction("Where is the library?", "Located in SHDL.", ["Campus Directory"], f"2026-11-0{i + 1}T10:00:00")
query_log.log_interaction("Is there parking?", "I'm sorry, I couldn't find that specific information in the current data.", [], "2026-11-05T10:00:00")
query_log.log_interaction("hi", "Hello!", [], "2026-11-05T10:01:00", intent="chitchat")
df = insights.load_frame()
s = insights.summarize(df)
check("insights: counts and knowledge-gap detection",
      s["total"] >= 5 and "Is there parking?" in s["gaps"]["example"].tolist() and "hi" not in s["gaps"]["example"].tolist())
check("insights: top question is the repeated one", s["top_questions"].iloc[0]["example"] == "Where is the library?" and s["top_questions"].iloc[0]["times"] == 3)
check("insights: CSV export works", b"question" in insights.export_csv(df))

# ── admin page (AppTest) ─────────────────────────────────────────────────
correct = config.get_secret("ADMIN_PASSWORD")
at = page("admin"); at.run()
check("admin logged out: login form, no tabs", len(at.tabs) == 0 and any(b.label == "Log in" for b in at.button) or any("Log in" in str(b) for b in at.get("form_submit_button")))
at.session_state["admin_authed"] = True
at.session_state["admin_last_seen"] = time.time() - 31 * 60
at.run()
check("admin: idle session is logged out with a notice", not at.session_state["admin_authed"] if "admin_authed" in at.session_state else True)
at = page("admin"); at.session_state["admin_authed"] = True; at.session_state["admin_last_seen"] = time.time(); at.run()
check("admin logged in: Insights/KB/Locations/Events tabs", {"Insights", "Knowledge base", "Locations", "Events"} <= {t.label for t in at.tabs} and not at.exception, str(at.exception))
check("admin Insights shows today's usage against the daily cap",
      any("Assistant usage today" in m.value and f"of {config.CHAT_DAILY_GLOBAL_MAX} requests" in m.value for m in at.markdown))
check("admin: logout button present", any("Log out" in b.label for b in at.button))

# ── Sources deep link ────────────────────────────────────────────────────
at = page("sources")
at.session_state["source_focus"] = {"doc": "2025 Academic Handbook.pdf", "page": 24,
                                    "passage": "Course withdrawal is permissible up to week seven (7) (long trimester)"}
at.run()
t = text(at)
check("Sources opens the cited document and page", "2025 Academic Handbook" in t and "Page 24 of 89" in t and not at.exception, str(at.exception))
at = page("sources"); at.query_params["doc"] = "2026 Academic Calendar.pdf"; at.query_params["page"] = "1"; at.run()
check("Sources accepts ?doc=&page= in the URL", "2026 Academic Calendar" in text(at) and "Page 1 of 1" in text(at))
at = page("sources"); at.run()
check("Sources: library lists documents with Open buttons", len([b for b in at.button if b.label == "Open"]) >= 5 and not at.exception, str(at.exception))
at.text_input(key="src_query").set_value("course withdrawal").run()
check("Sources: search shows result cards with Open page", any(b.label == "Open page" for b in at.button) and not at.exception, str(at.exception))
next(b for b in at.button if b.label == "Open page").click().run()
check("Sources: Open page loads the reader", any(b.label == "Next" for b in at.button) and not at.exception, str(at.exception))

# ── Places ───────────────────────────────────────────────────────────────
at = page("places"); at.run()
check("Places: landing shows offices & facilities and rooms by building, and the map", "Offices & facilities" in text(at) and "Classrooms & labs by building" in text(at) and "campus map" in text(at).lower() and not at.exception, str(at.exception))
at.text_input(key="places_query").set_value("FBLR0006A").run()
t = text(at)
check("Places: search by an OLD code finds the room", "FOB Lecture Room 1" in t and "1 place" in t, t[:200])
at.text_input(key="places_query").set_value("").run()
at.session_state["places_category"] = "Lab"; at.run()
_html = " ".join(m.body for m in at.markdown)
check("Places: no verification badges or status filter",
      "class='badge badge-" not in _html and "Unverified" not in _html and ">Official<" not in _html
      and not any(sb.label == "Verification" for sb in at.selectbox), _html[:200])
check("Places: category pill filters to labs", "57 places" in text(at) and not at.exception, text(at)[:200])
at.session_state["places_query"] = "zzzzqqq"; at.run()
check("Places: no match shows a friendly message with Clear filters", "No places match" in text(at) and any(b.label == "Clear filters" for b in at.button))

# ── Calculator target planner ───────────────────────────────────────────
import cgpa_calculator as calc  # noqa: E402
plan = calc.plan_target(3.67, 3.40, 60, 15)
check("Calculator: unreachable target is reported with the best achievable CGPA", plan["status"] == "unreachable" and abs(plan["best"] - 3.52) < 0.01)
plan = calc.plan_target(3.33, 3.20, 60, 15)  # (3.33*75 - 3.20*60) / 15 = 3.85
check("Calculator: needed GPA matches the hand calculation", plan["status"] == "reachable" and abs(plan["needed"] - 3.85) < 0.01 and plan["grade"] == "A-", str(plan))
check("Calculator: a target already safe is reported", calc.plan_target(2.0, 3.40, 60, 15)["status"] == "already")
at = page("calculator"); at.run()
check("Calculator page renders the planner without errors", "Plan a target" in text(at) and not at.exception, str(at.exception))

# ── Assistant page ───────────────────────────────────────────────────────
at = page("assistant"); at.run()
t = text(at)
check("Assistant: welcome card + suggestion chips on an empty chat", "Campus Assistant" in t and "Academic answers" in t and not at.exception)
check("Assistant: 'nearest lecture hall' suggestion removed", "nearest lecture hall" not in t.lower())
check("Assistant: chat input limited to 500 characters", at.chat_input[0].proto.max_chars == config.CHAT_MAX_CHARS)
check("Assistant: no privacy note above the input", "logged anonymously" not in t)

at = page("assistant")
at.session_state["messages"] = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Hello!", "log_id": None}]
at.session_state["chat_history"] = []
at.run()
check("Assistant: Regenerate is offered on the last answer only", len([b for b in at.button if b.label == "Regenerate"]) == 1 and not at.exception, str(at.exception))
check("Assistant: floating New chat button once a chat has started", len([b for b in at.button if b.label == "New chat"]) == 1)

# ── demo login gate (runs app.py itself; the page harness bypasses the gate) ─
from ui.login import _valid_user_id  # noqa: E402

check("Login: 11 letters+digits accepted", _valid_user_id("MMU12345ABC"))
for bad in ["short1", "MMU12345AB", "MMU12345ABCD", "ABCDEFGHIJK", "12345678901", "MMU-2345ABC"]:
    check(f"Login: user ID {bad!r} rejected", not _valid_user_id(bad))


def gate():
    a = AppTest.from_file("app.py", default_timeout=180)
    a.run()
    return a


def sign_in(a, uid, pw):
    a.text_input[0].set_value(uid)
    a.text_input[1].set_value(pw)
    next(b for b in a.button if b.label == "Sign In").click().run()


g = gate()
gt = text(g)
check("Login: the sign-in screen is shown before the app", "Sign In" in [b.label for b in g.button]
      and "Campus Assistant" in gt and "Academic answers" not in gt and not g.exception, str(g.exception))
check("Login: page says it is an unofficial demo, not CLiC", "not connected to any real MMU system" in gt and "CLiC" not in gt)
check("Login: no 'Sign in with Microsoft' button", not any("microsoft" in b.label.lower() for b in g.button))
sign_in(g, "short1", "secret123")
check("Login: a bad user ID shows an error and stays on the gate",
      any("exactly 11 characters" in e.value for e in g.error) and "demo_authed" not in g.session_state)
g = gate()
sign_in(g, "MMU12345ABC", "12345")
check("Login: a 5-character password is rejected", any("at least 6" in e.value for e in g.error) and "demo_authed" not in g.session_state)
g = gate()
sign_in(g, "MMU12345ABC", "secret1")
check("Login: valid ID + password opens the app", "Academic answers" in text(g) and not g.exception, str(g.exception))
check("Login: sidebar offers Sign out", any(b.label == "Sign out" for b in g.button))
next(b for b in g.button if b.label == "Sign out").click().run()
check("Login: Sign out returns to the sign-in screen", "Sign In" in [b.label for b in g.button] and "Academic answers" not in text(g))

if "--llm" in sys.argv:
    at = page("assistant"); at.run()
    at.session_state["quick_query"] = "Where is MNCR1001?"
    at.run()
    # AppTest records both the live render and the st.rerun() redraw of the same turn,
    # so count distinct messages (a real browser shows one of each: checked with Playwright).
    users = {m.markdown[0].value for m in at.chat_message if m.name == "user" and m.markdown}
    answers = {m.markdown[0].value for m in at.chat_message if m.name == "assistant" and m.markdown}
    check("Assistant: answer produced; welcome/chips disappear after the first message",
          len(users) == 1 and len(answers) == 1 and "Academic answers" not in text(at), f"{users} {len(answers)}")
    check("Assistant: feedback widget and citations rendered", len(at.get("feedback")) >= 1 and any("Campus Directory" in b.label for b in at.button), str([b.label for b in at.button]))
    time.sleep(7)
    at.session_state["quick_query"] = "Pukul berapa perpustakaan dibuka pada hari bekerja semasa trimester?"
    at.run()
    last = [m for m in at.chat_message if m.name == "assistant"][-1].markdown[0].value
    check("Assistant answers a Malay question in Malay", any(w in last.lower() for w in ("pada", "dibuka", "perpustakaan", "jam", "pagi", "malam")), last[:160])
    print("   malay answer:", last[:200].replace("\n", " "))
    time.sleep(7)
    at.session_state["quick_query"] = "图书馆考试周几点开门？"
    at.run()
    last = [m for m in at.chat_message if m.name == "assistant"][-1].markdown[0].value
    check("Assistant answers a Chinese question in Chinese", any("一" <= c <= "鿿" for c in last), last[:160])
    print("   chinese answer:", last[:200].replace("\n", " "))

print("\nALL PRODUCT CHECKS PASSED" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
