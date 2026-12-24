"""Visit days and times: what to offer, what the candidate chose, and booking it safely."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .config import IST
from .db import DB

HOLIDAYS = {(1, 26), (5, 1), (8, 15), (10, 2), (12, 25)}  # fixed-date holidays only
MONTHS = ["january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december"]
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def starts_at(slot: dict) -> datetime:
    return datetime.fromisoformat(f"{slot['date']}T{slot['time']}").replace(tzinfo=IST)


def label(slot: dict) -> str:
    """Wording that reads well aloud: 'Monday 28 December 2026 at 11:00 AM'."""
    s = starts_at(slot)
    return f"{s:%A} {s.day} {s:%B %Y} at {s:%I:%M %p}".replace(" at 0", " at ")


def default_setup(today: date) -> dict:
    """The next three working days, starting the day after tomorrow."""
    days, d = [], today + timedelta(days=2)
    while len(days) < 3:
        if d.weekday() != 6 and (d.month, d.day) not in HOLIDAYS:
            days.append(d.isoformat())
        d += timedelta(days=1)
    return {"venue": "Demo Life Insurance, Andheri East branch, Mumbai",
            "dates": days, "times": ["11:00", "14:00", "16:00"], "capacity": 3}


def save_setup(db: DB, setup: dict) -> None:
    """Replace the visit calendar without disturbing visits already booked."""
    wanted = {(d, t) for d in setup["dates"] for t in setup["times"]}
    with db.tx():
        for d, t in wanted:
            db.run("INSERT INTO slots(date,time,capacity,open) VALUES(?,?,?,1) "
                   "ON CONFLICT(date,time) DO UPDATE SET capacity=excluded.capacity, open=1",
                   d, t, setup["capacity"])
        for s in db.all("SELECT * FROM slots"):
            if (s["date"], s["time"]) not in wanted:
                if db.one("SELECT 1 FROM bookings WHERE slot_id=?", s["id"]):
                    db.run("UPDATE slots SET open=0 WHERE id=?", s["id"])
                else:
                    db.run("DELETE FROM slots WHERE id=?", s["id"])


def with_counts(db: DB) -> list[dict]:
    return db.all("""SELECT s.*, (SELECT COUNT(*) FROM bookings b WHERE b.slot_id=s.id
                     AND b.status IN ('BOOKED','CONFIRMED')) AS booked FROM slots s ORDER BY date, time""")


def to_offer(db: DB, now: datetime, limit: int, notice_hours: int, pending: dict[int, int]) -> list[dict]:
    """Pick a few open slots, spread across days, favouring the emptiest.

    `pending` counts slots being offered on calls in progress, so that parallel
    calls are steered towards different slots.
    """
    earliest = now + timedelta(hours=notice_hours)
    by_day: dict[str, list[dict]] = {}
    for s in with_counts(db):
        if s["open"] and s["booked"] < s["capacity"] and starts_at(s) >= earliest:
            by_day.setdefault(s["date"], []).append(s)
    for day in by_day.values():
        day.sort(key=lambda s: ((s["booked"] + pending.get(s["id"], 0)) / s["capacity"], s["time"]))
    picked: list[dict] = []
    while len(picked) < limit and any(by_day.values()):
        for day in by_day.values():
            if day and len(picked) < limit:
                picked.append(day.pop(0))
    picked.sort(key=lambda s: (s["date"], s["time"]))
    return [{"id": s["id"], "date": s["date"], "time": s["time"]} for s in picked]


def _parse_time(text: str) -> set[str]:
    """Possible 24-hour times for '11:00', '2 pm', '4'. Bare 1-7 means afternoon."""
    m = re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*([ap])?\.?\s*m?\b", text.lower())
    if not m:
        return set()
    hour, minute, half = int(m[1]), int(m[2] or 0), m[3]
    if hour > 23 or minute > 59:
        return set()
    if half == "p" and hour < 12:
        hour += 12
    elif half == "a" and hour == 12:
        hour = 0
    elif not half and 1 <= hour <= 7 and not re.match(r"\s*0\d", text):
        hour += 12
    return {f"{hour:02d}:{minute:02d}"}


def match(offered: list[dict], day_text: str, time_text: str) -> dict | None:
    """Map what the call extracted to exactly one offered slot, or None.

    Never guesses: an unclear or un-offered choice goes to the booking agent instead.
    """
    day, options = str(day_text or "").strip().lower(), list(offered)
    if not day:
        return None
    if m := re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", day):
        iso = f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}"
        options = [s for s in options if s["date"] == iso]
    elif m := re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-]\d{2,4})?\b", day):  # Indian day/month order
        options = [s for s in options if (date.fromisoformat(s["date"]).day,
                                          date.fromisoformat(s["date"]).month) == (int(m[1]), int(m[2]))]
    else:
        month = next((i for i, name in enumerate(MONTHS, 1) if name[:3] in re.findall(r"[a-z]{3}", day)
                      or name in day), None)
        number = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", day)
        weekday = next((i for i, name in enumerate(DAYS) if name in day), None)
        if not number and weekday is None:
            return None
        if number:
            options = [s for s in options if date.fromisoformat(s["date"]).day == int(number[1])]
            if month:
                options = [s for s in options if date.fromisoformat(s["date"]).month == month]
        if weekday is not None:
            options = [s for s in options if date.fromisoformat(s["date"]).weekday() == weekday]
    times = _parse_time(str(time_text or ""))
    if times:
        options = [s for s in options if s["time"] in times]
    return options[0] if len(options) == 1 else None


def book(db: DB, lead_id: int, slot_id: int, now: datetime) -> bool:
    """Book, or move, a visit. False if the slot filled up in the meantime."""
    with db.tx():
        slot = db.one("SELECT * FROM slots WHERE id=?", slot_id)
        taken = db.one("""SELECT COUNT(*) n FROM bookings WHERE slot_id=? AND lead_id<>?
                          AND status IN ('BOOKED','CONFIRMED')""", slot_id, lead_id)["n"]
        if not slot or not slot["open"] or taken >= slot["capacity"]:
            return False
        release(db, lead_id)
        db.run("INSERT INTO bookings(lead_id,slot_id,status,created_at) VALUES(?,?,'BOOKED',?)",
               lead_id, slot_id, now.isoformat(timespec="seconds"))
        return True


def release(db: DB, lead_id: int) -> None:
    db.run("UPDATE bookings SET status='RELEASED' WHERE lead_id=? AND status IN ('BOOKED','CONFIRMED')", lead_id)


def active(db: DB, lead_id: int) -> dict | None:
    return db.one("""SELECT b.id booking_id, b.status booking_status, b.confirm_called, s.*
                     FROM bookings b JOIN slots s ON s.id=b.slot_id
                     WHERE b.lead_id=? AND b.status IN ('BOOKED','CONFIRMED')""", lead_id)
