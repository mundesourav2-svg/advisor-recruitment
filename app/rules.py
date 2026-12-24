"""Turn a finished call into a decision.

The voice agent collects facts; this module decides. It is a pure function with no
database or network access, so the same code runs on live calls and in the scenario suite.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import slots
from .agents import BOOK, CONFIRM, SCREEN
from .config import Config

EDUCATION = ["Below 10th", "10th pass", "12th pass", "Graduate or above"]


@dataclass
class Decision:
    status: str                      # new lead status, or "" to leave it unchanged
    reason: str = ""
    slot: dict | None = None         # visit to book
    follow_up: str | None = None     # workflow to run next
    callback_at: str = ""            # when the candidate asked to be called
    reached: bool = True             # a person answered and talked
    facts: dict = field(default_factory=dict)


def yes_no(value) -> str:
    """'yes', 'no' or '' for anything unclear."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = str(value or "").strip().lower()
    first = re.split(r"[\s,.।!]+", text)[0]
    if first in {"हाँ", "हां", "हो", "होय"}:
        return "yes"
    if first in {"नहीं", "नही", "नाही"}:
        return "no"
    if re.match(r"(yes|true|y)\b", text):
        return "yes"
    if re.match(r"(no|false|n)\b(?!\s*(answer|information|data|response|t\b))", text):
        return "no"
    return ""


def text(value) -> str:
    s = str(value if value is not None else "").strip()
    return "" if s.lower() in {"", "unknown", "none", "null", "n/a", "na", "empty", "not stated", "not mentioned"} else s


def education_level(value) -> int | None:
    """Index into EDUCATION, or None if unclear. Also reads common degrees and Hindi or Marathi words."""
    t = text(value).lower()
    if not t:
        return None
    if re.search(r"below|under 10|\b[1-9]th\b|आठवी|नववी|आठवीं|नौवीं", t):
        return 0
    if re.search(r"graduat|bachelor|degree|master|engineer|\bb\.?\s?(com|a|sc|tech|e|ed|arch)\b|\bm\.?\s?(com|a|sc|tech|e)\b"
                 r"|\b(mba|mca|bms|bca|llb|pgdm?|ca|mbbs|phd)\b|पदवी|स्नातक|ग्रेजु|ग्रॅज्यु|ग्रैजु", t):
        return 3
    if re.search(r"12|10\s?\+\s?2|hsc|diploma|twel[fv]|inter|बारावी|बारहवीं|१२", t):
        return 2
    if re.search(r"10|ssc|matric|tenth|दहावी|दसवीं|१०", t):
        return 1
    return None


def eligibility(result: dict, cfg: Config) -> tuple[list[str], list[str], dict]:
    """(reasons not met, questions unanswered, cleaned facts)"""
    failed, missing = [], []
    age_match = re.search(r"\d{1,3}", text(result.get("age")))
    age = int(age_match[0]) if age_match else None
    if age is None:
        missing.append("age")
    elif age < cfg.min_age:
        failed.append(f"under {cfg.min_age}")

    level = education_level(result.get("education"))
    if level is None:
        missing.append("education")
    elif level < EDUCATION.index(cfg.min_education):
        failed.append(f"education below {cfg.min_education}")

    reach = yes_no(result.get("can_reach_venue"))
    if not reach:
        missing.append("travel to the venue")
    elif reach == "no":
        failed.append("cannot travel to the Mumbai venue")

    other = yes_no(result.get("other_life_insurer"))
    if not other:
        missing.append("other life insurer")
    elif other == "yes":
        failed.append("already an agent for another life insurer")

    facts = {"Age": age, "Education": EDUCATION[level] if level is not None else None,
             "Lives in": text(result.get("area")) or None,
             "Can reach venue": reach.title() or None, "Agent elsewhere": other.title() or None,
             "Time": text(result.get("time_commitment")) or None,
             "Sales experience": text(result.get("sales_experience")) or None}
    return failed, missing, {k: v for k, v in facts.items() if v is not None}


def decide(workflow: str, call: dict, offered: list[dict], cfg: Config) -> Decision:
    result = call.get("result") or {}
    status = call.get("status")
    if status == "BALANCE_EXHAUSTED":
        return Decision("", "Hunar calling minutes are used up", reached=False, follow_up=workflow)
    if status == "CANCELLED":
        return Decision("NEEDS_REVIEW", "Call was cancelled before it was made", reached=False)
    if status in ("NOT_CONNECTED", "FAILED"):
        return Decision("NO_ANSWER", "Did not pick up" if status == "NOT_CONNECTED" else "Call failed", reached=False)
    if call.get("answered_by") == "MACHINE":
        return Decision("NO_ANSWER", "Reached voicemail", reached=False)
    if call.get("engagement_status") == "NOT_ENGAGED" and not text(result.get("interested")):
        return Decision("NO_ANSWER", "Picked up but did not talk", reached=False)
    if not result:
        return Decision("NEEDS_REVIEW", "Hunar returned no result for this call")

    # These come before everything else, whatever the rest of the result says.
    if yes_no(result.get("do_not_call")) == "yes":
        return Decision("DO_NOT_CALL", "Asked not to be called again")
    if yes_no(result.get("right_person")) == "no":
        return Decision("WRONG_NUMBER", "Someone else uses this number")

    slot = slots.match(offered, result.get("visit_date"), result.get("visit_time"))
    asked = text(result.get("visit_date"))
    no_slot = ("Asked for a visit time that was not on offer" if asked else "No visit time agreed yet")
    interested, callback = yes_no(result.get("interested")), text(result.get("callback_at"))
    declined = text(result.get("decline_reason")) or "No reason given"

    if workflow == SCREEN:
        failed, missing, facts = eligibility(result, cfg)
        if interested == "no":
            return Decision("NOT_INTERESTED", declined, facts=facts)
        if failed:
            reason = "; ".join(failed)
            return Decision("NOT_ELIGIBLE", reason[0].upper() + reason[1:], facts=facts)
        if callback and missing:
            return Decision("CALLBACK", "Asked to be called later", follow_up=SCREEN, callback_at=callback, facts=facts)
        if missing or not interested:
            gaps = missing + ([] if interested else ["interest"])
            return Decision("NEEDS_REVIEW", "Not answered: " + ", ".join(gaps), facts=facts)
        if slot:
            return Decision("BOOKED", slots.label(slot), slot=slot, facts=facts)
        return Decision("QUALIFIED", no_slot, follow_up=BOOK, callback_at=callback, facts=facts)

    if workflow == BOOK:
        if interested == "no":
            return Decision("NOT_INTERESTED", declined)
        if slot:
            return Decision("BOOKED", slots.label(slot), slot=slot)
        return Decision("QUALIFIED", no_slot, follow_up=BOOK, callback_at=callback)

    assert workflow == CONFIRM
    attending = text(result.get("attending")).lower()
    if attending.startswith("resched") or (slot and not attending.startswith("yes")):
        if slot:
            return Decision("BOOKED", "Moved to " + slots.label(slot), slot=slot)
        return Decision("QUALIFIED", "Cannot make the booked time", follow_up=BOOK, callback_at=callback)
    if yes_no(attending) == "yes":
        return Decision("CONFIRMED", "Said they will attend")
    if yes_no(attending) == "no" or interested == "no":
        return Decision("CANCELLED", declined)
    return Decision("", "Did not say clearly whether they will attend")
