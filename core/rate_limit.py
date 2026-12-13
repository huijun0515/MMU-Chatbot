"""
Limits on requests that cost a Gemini call (a chat answer, a voice transcription).

Three layers, checked in this order:

  1. per browser session   sliding window in st.session_state (CHAT_RATE_LIMIT_*).
                           Cheap and immediate, but a page refresh starts a new session.
  2. per client IP         sliding window in SQLite (CHAT_IP_RATE_LIMIT_*), so a refresh
                           does not reset it. Only when st.context.ip_address is known
                           (it is None on localhost). Generous by default: on a campus
                           network many students share one public IP.
  3. global, per day       a cap on all requests per Malaysian calendar day
                           (CHAT_DAILY_GLOBAL_MAX), stored in SQLite, so the API bill
                           has a hard ceiling whatever the sessions/IPs do.

Privacy: the IP is stored only as a salted one-way hash, and usage rows are deleted
after USAGE_LOG_RETENTION_HOURS.
"""

import datetime as dt
import hashlib
import time
from dataclasses import dataclass

from core import config, db

_MYT = dt.timezone(dt.timedelta(hours=8))  # Malaysia has no daylight saving


@dataclass
class Decision:
    allowed: bool
    wait: int = 0          # seconds until a retry can succeed (0 if allowed)
    reason: str = ""       # "" | "session" | "ip" | "daily"


# ── 1. per session (unchanged behaviour) ─────────────────────────────────
def _session_check(store, now):
    window = config.CHAT_RATE_LIMIT_WINDOW_SECONDS
    stamps = [t for t in store.get("rate_limit_calls", []) if now - t < window]
    store["rate_limit_calls"] = stamps
    if len(stamps) >= config.CHAT_RATE_LIMIT_MAX:
        return max(1, int(window - (now - stamps[0])) + 1)
    return 0


def try_acquire(store, now=None):
    """Session-only limit (kept for callers/tests that have no database). Returns (allowed, wait)."""
    now = time.time() if now is None else now
    wait = _session_check(store, now)
    if wait:
        return False, wait
    store["rate_limit_calls"].append(now)
    return True, 0


# ── 2 + 3. shared limits in SQLite ───────────────────────────────────────
def _ip_key(ip):
    if not isinstance(ip, str) or not ip:
        return ""
    return hashlib.sha256((config.USAGE_HASH_SALT + ip).encode("utf-8")).hexdigest()[:16]


def _day_start(now):
    local = dt.datetime.fromtimestamp(now, _MYT)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _seconds_to_midnight(now):
    return max(1, int(_day_start(now) + 86400 - now))


def acquire(store, ip=None, kind="chat", now=None):
    """
    Take one slot for a Gemini request, or say why not.

    `store` is st.session_state (or any dict); `ip` is st.context.ip_address (may be None).
    The request is recorded only when every layer allows it.
    """
    now = time.time() if now is None else now
    wait = _session_check(store, now)
    if wait:
        return Decision(False, wait, "session")

    db.ensure_ready()
    key = _ip_key(ip)
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")  # count-then-insert must not interleave between sessions
        used_today = conn.execute("SELECT COUNT(*) FROM usage_log WHERE ts >= ?", (_day_start(now),)).fetchone()[0]
        if used_today >= config.CHAT_DAILY_GLOBAL_MAX:
            conn.rollback()
            return Decision(False, _seconds_to_midnight(now), "daily")
        if key:
            window = config.CHAT_IP_RATE_LIMIT_WINDOW_SECONDS
            recent = conn.execute("SELECT ts FROM usage_log WHERE ip_hash = ? AND ts > ? ORDER BY ts",
                                  (key, now - window)).fetchall()
            if len(recent) >= config.CHAT_IP_RATE_LIMIT_MAX:
                conn.rollback()
                return Decision(False, max(1, int(window - (now - recent[0][0])) + 1), "ip")
        conn.execute("INSERT INTO usage_log (ts, ip_hash, kind) VALUES (?, ?, ?)", (now, key, kind))
        conn.execute("DELETE FROM usage_log WHERE ts < ?", (now - config.USAGE_LOG_RETENTION_HOURS * 3600,))
        conn.commit()
    finally:
        conn.close()
    store["rate_limit_calls"].append(now)
    return Decision(True)


def usage_today(now=None):
    """{"total", "chat", "voice", "limit"} for the admin dashboard."""
    now = time.time() if now is None else now
    db.ensure_ready()
    conn = db.connect()
    try:
        rows = conn.execute("SELECT kind, COUNT(*) FROM usage_log WHERE ts >= ? GROUP BY kind",
                            (_day_start(now),)).fetchall()
    finally:
        conn.close()
    counts = {k: n for k, n in rows}
    return {"total": sum(counts.values()), "chat": counts.get("chat", 0), "voice": counts.get("voice", 0),
            "limit": config.CHAT_DAILY_GLOBAL_MAX}


MESSAGES = {
    "session": "You're sending messages very quickly. Please wait {wait}s and try again.",
    "ip": "Lots of questions are coming from your network right now. Please wait {wait}s and try again.",
    "daily": ("The assistant has reached its daily usage limit. Please try again tomorrow, or contact the "
              "Student Service Centre (ssc@mmu.edu.my) if it's urgent."),
}


def message(decision):
    return MESSAGES.get(decision.reason, "Please try again in a moment.").format(wait=decision.wait)
