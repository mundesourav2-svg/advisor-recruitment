"""SIMULATED Hunar API, used when HUNAR_MODE=simulated. No phone is ever dialled.

It implements the same paths, fields, validation errors and status progression as the public
API reference, so the app runs the same client code in both modes. What is invented here is
the candidate's side of the conversation: each lead follows one of the PERSONAS below, taken
from the 'Simulated behaviour' column or, if that is absent, from the phone number.
"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, timedelta

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .config import now

app = FastAPI()
AGENTS: dict[str, dict] = {}
CALLS: dict[str, dict] = {}
SPEED = {"ring": 1.0, "talk": 2.5}  # simulated seconds; tests set these to 0

BASE = {"right_person": "Yes", "interested": "Yes", "do_not_call": "No", "callback_at": "", "visit_date": "",
        "visit_time": "", "decline_reason": "", "ai_disclosed": "Yes", "income_promised": "No",
        "sensitive_info_asked": "No"}
GOOD = {"age": "31", "education": "Graduate or above", "area": "Andheri", "can_reach_venue": "Yes",
        "other_life_insurer": "No", "time_commitment": "Part time", "sales_experience": "2 years in retail sales"}
UNKNOWN = {"age": "", "education": "", "area": "", "can_reach_venue": "Unknown", "other_life_insurer": "Unknown",
           "time_commitment": "", "sales_experience": ""}

# persona: what happens on the screening call. "slot" is the index of the offered time they take.
PERSONAS = {
    "books_first_time": {**GOOD, "slot": 0, "call_summary": "Qualified and chose the first visit time offered."},
    "books_later_time": {**GOOD, "age": "42", "education": "12th pass", "area": "Thane", "time_commitment": "Full time",
                         "slot": -1, "call_summary": "Qualified and chose a later visit time."},
    "undecided": {**GOOD, "age": "26", "area": "Borivali",
                  "call_summary": "Qualified but wanted to check their calendar before choosing a time."},
    "reschedules": {**GOOD, "age": "35", "area": "Chembur", "slot": 0, "call_summary": "Qualified and chose a visit time."},
    "cancels": {**GOOD, "age": "29", "area": "Mulund", "slot": 1, "call_summary": "Qualified and chose a visit time."},
    "below_10th": {**GOOD, "age": "24", "education": "Below 10th", "area": "Kurla",
                   "call_summary": "Interested, but studied only up to 8th standard."},
    "agent_elsewhere": {**GOOD, "age": "38", "area": "Vashi", "other_life_insurer": "Yes",
                        "call_summary": "Already an active agent with another life insurer."},
    "lives_far": {**GOOD, "age": "33", "area": "Nashik", "can_reach_venue": "No",
                  "call_summary": "Lives in Nashik and cannot travel to Mumbai."},
    "not_interested": {**UNKNOWN, "interested": "No", "decline_reason": "Found a full-time job",
                       "call_summary": "No longer looking, has found a job."},
    "do_not_call": {**UNKNOWN, "interested": "No", "do_not_call": "Yes", "call_summary": "Asked not to be called again."},
    "wrong_number": {**UNKNOWN, "right_person": "No", "interested": "Unknown",
                     "call_summary": "The number belongs to someone else."},
    "asks_callback": {**UNKNOWN, "callback": True, "call_summary": "Was at work and asked to be called later."},
    "skips_a_question": {**GOOD, "age": "45", "education": "", "area": "Bandra", "slot": 0,
                         "call_summary": "Chose a visit time, but the education question was not answered."},
    "agent_overpromises": {**GOOD, "age": "27", "area": "Powai", "slot": 0, "income_promised": "Yes",
                           "call_summary": "Chose a visit time after the agent mentioned a monthly earning figure."},
    "wrong_time_noted": {**GOOD, "age": "30", "area": "Ghatkopar", "sunday": True,
                         "call_summary": "Agreed to visit on Sunday."},
    "answers_second_time": {**GOOD, "age": "40", "area": "Malad", "slot": 0, "call_summary": "Qualified and chose a visit time."},
    "never_answers": {},
}
BY_LAST_DIGIT = ["books_first_time", "books_later_time", "undecided", "not_interested", "answers_second_time",
                 "books_first_time", "below_10th", "reschedules", "never_answers", "agent_elsewhere"]


def fail(status: int, message: str, field: str | None = None):
    details = [{"field_name": field, "error_msg": message}] if field else []
    return JSONResponse({"success": False, "message": message, "details": details}, status)


@app.middleware("http")
async def require_key(request: Request, call_next):
    if not request.headers.get("x-api-key"):
        return fail(401, "API key is missing or invalid")
    return await call_next(request)


def _save_agent(agent: dict, body: dict) -> dict:
    agent.update(body)
    text = " ".join([agent["introduction"], agent["objective"], agent["reference_information"]])
    names = set(re.findall(r"{(\w+)}", text)) - {"callee_name", "persona_name"}
    agent.update(custom_variables=sorted(names), result_variables=list(agent["result_schema"]),
                 agent_prompt="[Simulated prompt]\n" + agent["objective"] + "\n" + agent["reference_information"],
                 result_prompt="[Simulated result prompt]", status="ACTIVE", voice_name=agent.get("persona_name"),
                 rewrite_metadata={"version": "v1", "status": "SUCCEEDED"})
    return agent


@app.get("/agents/")
async def list_agents(page: int = 1, page_size: int = 20):
    rows = list(AGENTS.values())
    return {"count": len(rows), "next": None, "previous": None, "results": rows[(page - 1) * page_size:page * page_size]}


@app.post("/agents/")
async def create_agent(request: Request):
    body = await request.json()
    for field in ("name", "voice_persona", "role", "sector", "objective", "introduction", "reference_information"):
        if field not in body:
            return fail(422, f"Validation Failed for fields: {field}", field)
    if not 3 <= len(body["name"]) <= 64:
        return fail(422, "Validation Failed for fields: name", "name")
    agent = _save_agent({"id": str(uuid.uuid4()), "created_at": now().isoformat()}, body)
    AGENTS[agent["id"]] = agent
    return agent


@app.get("/agents/{agent_id}/")
async def get_agent(agent_id: str):
    return AGENTS.get(agent_id) or fail(404, "Agent not found")


@app.put("/agents/{agent_id}/")
async def update_agent(agent_id: str, request: Request):
    if agent_id not in AGENTS:
        return fail(404, "Agent not found")
    return _save_agent(AGENTS[agent_id], await request.json())


@app.get("/numbers/")
async def numbers():
    return {"count": 0, "next": None, "previous": None, "results": []}


@app.post("/calls/")
async def create_call(request: Request):
    body = await request.json()
    agent = AGENTS.get(body.get("agent_id"))
    if not agent:
        return fail(404, "Agent not found")
    if not re.fullmatch(r"\+\d{8,15}", body.get("mobile_number", "")):
        return fail(422, "Validation Failed for fields: mobile_number", "mobile_number")
    data = body.get("custom_data") or {}
    missing = [v for v in agent["custom_variables"] if v not in data]
    if missing:
        return fail(422, f"Custom data required keys are missing: {missing}", "custom_data")
    if any(not isinstance(v, str) for v in data.values()):
        return fail(422, "Validation Failed for fields: custom_data", "custom_data")
    call = {"id": str(uuid.uuid4()), "agent_id": agent["id"], "request_id": body.get("request_id") or str(uuid.uuid4()),
            "callee_name": body["callee_name"], "mobile_number": body["mobile_number"], "custom_data": data,
            "language": agent["language"], "timezone": "Asia/Kolkata", "status": "NOT_STARTED",
            "lifecycle_status": "NOT_STARTED", "result": None, "recording_url": None, "answered_by": None,
            "engagement_status": None, "duration_seconds": 0, "user_speech_duration": 0,
            "created_at": now().isoformat(), "_t0": time.monotonic(), "_outcome": _outcome(agent, body)}
    CALLS[call["id"]] = call
    return _view(call)


@app.get("/calls/")
async def list_calls(agent_id: str | None = None, page: int = 1, page_size: int = 10):
    rows = [_view(c) for c in reversed(CALLS.values()) if agent_id in (None, c["agent_id"])]
    return {"count": len(rows), "next": None, "previous": None, "results": rows[(page - 1) * page_size:page * page_size]}


@app.get("/calls/{call_id}/")
async def get_call(call_id: str):
    return _view(CALLS[call_id]) if call_id in CALLS else fail(404, "Call not found")


def _view(call: dict) -> dict:
    """Advance the call by elapsed time, then return it in the public shape."""
    if call["status"] not in ("COMPLETED", "NOT_CONNECTED"):
        elapsed = time.monotonic() - call["_t0"]
        if elapsed >= SPEED["ring"] and call["_outcome"] is None:
            call.update(status="NOT_CONNECTED", lifecycle_status="NOT_CONNECTED")
        elif elapsed >= SPEED["ring"] + SPEED["talk"]:
            call.update(status="COMPLETED", lifecycle_status="COMPLETED", answered_by="HUMAN",
                        engagement_status="ENGAGED", ended_at=now().isoformat(), **call["_outcome"])
        else:
            call.update(status="IN_PROGRESS" if elapsed >= SPEED["ring"] else "RINGING", lifecycle_status="IN_PROGRESS")
    return {k: v for k, v in call.items() if not k.startswith("_")}


def _pick(options: str, index: int) -> dict:
    chosen = [o.strip() for o in options.split(";") if o.strip()]
    if not chosen:
        return {}
    at = datetime.strptime(chosen[max(-len(chosen), min(index, len(chosen) - 1))], "%A %d %B %Y at %I:%M %p")
    return {"visit_date": f"{at:%Y-%m-%d}", "visit_time": f"{at:%H:%M}"}


def _outcome(agent: dict, body: dict) -> dict | None:
    """What the simulated candidate does on this call. None means nobody picks up."""
    data, phone = body["custom_data"], body["mobile_number"]
    persona = data.get("sim_persona") if data.get("sim_persona") in PERSONAS else BY_LAST_DIGIT[int(phone[-1])]
    history = sum(1 for c in CALLS.values() if c["mobile_number"] == phone and c["agent_id"] == agent["id"])
    if persona == "never_answers" or (persona == "answers_second_time" and history == 0):
        return None
    fields, script, seconds = agent["result_schema"], dict(PERSONAS[persona]), 118
    options = data.get("slot_options", "")
    if "attending" in fields:  # confirmation call
        result, seconds = {**BASE, "attending": "Yes", "call_summary": "Confirmed they will attend."}, 41
        if persona == "reschedules" and history == 0:
            result.update(attending="Reschedule", call_summary="Asked to move the visit to another day.", **_pick(options, -1))
        elif persona == "cancels":
            result.update(attending="No", decline_reason="Family commitment", call_summary="Can no longer attend.")
    elif "age" not in fields:  # booking follow-up
        result, seconds = {**BASE, "call_summary": "Chose a visit time.", **_pick(options, 1)}, 58
    else:
        if persona == "asks_callback" and history > 0:
            script = dict(PERSONAS["books_first_time"])
        result = {**BASE, **{k: v for k, v in script.items() if k in fields}}
        if "slot" in script:
            result.update(_pick(options, script["slot"]))
        if script.get("callback"):
            result["callback_at"] = f"{now() + timedelta(hours=3):%Y-%m-%d %H:%M}"
        if script.get("sunday"):
            day = now().date() + timedelta(days=(6 - now().weekday()) % 7 or 7)
            result.update(visit_date=day.isoformat(), visit_time="11:00")
        if result["interested"] != "Yes":
            seconds = 27
    return {"result": result, "duration_seconds": float(seconds), "duration_minutes": round(seconds / 60, 2),
            "user_speech_duration": round(seconds * 0.38, 1), "call_ended_by": "AGENT"}
