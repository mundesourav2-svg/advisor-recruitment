"""Web app: the recruiter's page, its JSON API and the Hunar webhook."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook
from pydantic import BaseModel, Field, field_validator

from . import agents, config, evals, leads, mock_hunar, slots
from .db import DB
from .engine import Engine
from .hunar import HunarClient, signature_ok

log = logging.getLogger("app")
STATIC = Path(__file__).with_name("static")
SAMPLE = Path(__file__).parent.parent / "data" / "sample_leads.xlsx"
STOPPED = ("NOT_INTERESTED", "NOT_ELIGIBLE", "WRONG_NUMBER", "DO_NOT_CALL", "CANCELLED")
STAGES = {
    "uploaded": "1=1",
    "reached": "l.reached_at IS NOT NULL",
    "qualified": "l.qualified_at IS NOT NULL",
    "booked": "b.id IS NOT NULL",
    "confirmed": "b.status='CONFIRMED'",
    "review": "l.status='NEEDS_REVIEW'",
    "stopped": f"(l.status IN {STOPPED} OR (l.status='NO_ANSWER' AND l.next_workflow IS NULL AND c.id IS NULL))",
}
LEADS_FROM = """FROM leads l
    LEFT JOIN bookings b ON b.lead_id=l.id AND b.status IN ('BOOKED','CONFIRMED')
    LEFT JOIN slots s ON s.id=b.slot_id
    LEFT JOIN calls c ON c.lead_id=l.id AND c.done=0"""


class Setup(BaseModel):
    venue: str = Field(min_length=3, max_length=200)
    dates: list[date] = Field(min_length=1, max_length=30)
    times: list[str] = Field(min_length=1, max_length=12)
    capacity: int = Field(ge=1, le=500)

    @field_validator("times")
    @classmethod
    def clean_times(cls, v):
        return sorted({f"{datetime.strptime(t, '%H:%M'):%H:%M}" for t in v})


class TestLead(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    phone: str
    language: str = "HINDI"


class Action(BaseModel):
    action: str
    slot_id: int | None = None


def create_app(cfg: config.Config | None = None, run_loop: bool = True) -> FastAPI:
    cfg = cfg or config.load()
    if cfg.problems():
        raise SystemExit("Configuration problem: " + " ".join(cfg.problems()))
    db = DB(cfg.db_path)
    if cfg.live:
        hunar = HunarClient(cfg.base_url, cfg.api_key)
    else:
        hunar = HunarClient("http://simulated", "simulated", httpx.ASGITransport(app=mock_hunar.app))
    engine = Engine(db, hunar, cfg)
    if not db.get("setup"):
        db.set("setup", slots.default_setup(config.now().date()))
    if not slots.with_counts(db):
        slots.save_setup(db, db.get("setup"))

    async def loop():
        while True:
            try:
                await engine.tick()
            except Exception:
                log.exception("Engine tick failed; trying again")
            await asyncio.sleep(1)

    @asynccontextmanager
    async def lifespan(_):
        task = asyncio.create_task(loop()) if run_loop else None
        yield
        if task:
            task.cancel()
        await hunar.http.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine, app.state.db = engine, db

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if cfg.app_password and path not in ("/webhooks/hunar", "/healthz"):
            sent = request.headers.get("authorization", "")
            want = "Basic " + base64.b64encode(f"recruiter:{cfg.app_password}".encode()).decode()
            if not secrets.compare_digest(sent.encode(), want.encode()):
                return Response("Sign in needed", 401, {"WWW-Authenticate": 'Basic realm="Advisor recruitment"'})
        # Browsers cannot add this header from another site without permission, which blocks forged requests.
        if path.startswith("/api/") and request.method != "GET" and request.headers.get("x-requested-with") != "console":
            return JSONResponse({"detail": "Request must come from the recruiter page."}, 403)
        return await call_next(request)

    # ---- reading -------------------------------------------------------------------------

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/api/state")
    async def state():
        t = config.now()
        counts = {k: db.one(f"SELECT COUNT(*) n {LEADS_FROM} WHERE {w}")["n"] for k, w in STAGES.items()}
        waiting = db.one("SELECT COUNT(*) n, MIN(next_at) at FROM leads WHERE next_workflow IS NOT NULL")
        visits = db.all("""SELECT b.slot_id, b.status, l.id, l.name, l.phone, l.area FROM bookings b
                           JOIN leads l ON l.id=b.lead_id WHERE b.status IN ('BOOKED','CONFIRMED') ORDER BY l.name""")
        return {
            "mode": cfg.mode, "company": cfg.company, "paused": db.get("paused", False), "alert": db.get("alert"),
            "calling_open": engine.in_window(t), "window": f"{cfg.window_start} to {cfg.window_end}",
            "next_open": engine.next_window(t).isoformat(), "live_numbers": len(cfg.live_numbers),
            "counts": counts, "not_started": db.one("SELECT COUNT(*) n FROM leads WHERE status='NEW' AND next_workflow IS NULL "
                                                    "AND NOT EXISTS (SELECT 1 FROM calls c WHERE c.lead_id=leads.id)")["n"],
            "on_call": db.one("SELECT COUNT(*) n FROM calls WHERE done=0")["n"], "waiting": waiting,
            "setup": db.get("setup"), "slots": [{**s, "label": slots.label(s)} for s in slots.with_counts(db)],
            "visits": visits,
        }

    @app.get("/api/leads")
    async def lead_list(stage: str = "uploaded", q: str = "", limit: int = 200):
        where = STAGES.get(stage, "1=1")
        like = f"%{q.strip()}%"
        rows = db.all(f"""SELECT l.id, l.name, l.phone, l.language, l.area, l.source, l.status, l.reason, l.next_workflow,
                          l.next_at, l.attempts, b.status booking, s.date, s.time, c.workflow calling, c.status call_status
                          {LEADS_FROM} WHERE {where} AND (l.name LIKE ? OR l.phone LIKE ? OR l.area LIKE ?)
                          ORDER BY l.id LIMIT ?""", like, like, like, min(limit, 500))
        for r in rows:
            r["visit"] = slots.label(r) if r["date"] else None
        return rows

    def lead_or_404(lead_id: int) -> dict:
        lead = db.one("SELECT * FROM leads WHERE id=?", lead_id)
        if not lead:
            raise HTTPException(404, "This candidate no longer exists.")
        return lead

    @app.get("/api/leads/{lead_id}")
    async def lead_detail(lead_id: int):
        lead = lead_or_404(lead_id)
        calls = db.all("SELECT * FROM calls WHERE lead_id=? ORDER BY id DESC", lead_id)
        for c in calls:
            detail = json.loads(c.pop("detail"))
            c.update(title=agents.WORKFLOWS[c["workflow"]], checks=json.loads(c["checks"] or "[]"),
                     offered=[slots.label(s) for s in json.loads(c["offered"])], result=detail.get("result"),
                     recording_url=detail.get("recording_url"), duration=detail.get("duration_seconds"))
        visit = slots.active(db, lead_id)
        return {**lead, "facts": json.loads(lead["facts"]), "extra": json.loads(lead["extra"]), "calls": calls,
                "visit": {**visit, "label": slots.label(visit)} if visit else None,
                "events": db.all("SELECT at, text FROM events WHERE lead_id=? ORDER BY id DESC", lead_id)}

    @app.get("/api/quality")
    async def quality():
        tally, flagged, scored = {}, [], 0
        for c in db.all("""SELECT c.id, c.lead_id, c.workflow, c.checks, c.detail, l.name FROM calls c
                           JOIN leads l ON l.id=c.lead_id WHERE c.done=1 AND c.checks IS NOT NULL ORDER BY c.id DESC"""):
            checks = json.loads(c["checks"])
            scored += bool(checks)
            for k in checks:
                row = tally.setdefault(k["name"], {"name": k["name"], "pass": 0, "fail": 0})
                if k["result"] in row:
                    row[k["result"]] += 1
            failed = [k["problem"] for k in checks if k["result"] == "fail"]
            if failed:
                flagged.append({"lead_id": c["lead_id"], "name": c["name"], "call": agents.WORKFLOWS[c["workflow"]],
                                "failed": failed, "recording_url": json.loads(c["detail"]).get("recording_url")})
        rows = db.all("SELECT workflow, language, name, prompt, checks FROM agents ORDER BY language")
        rows.sort(key=lambda r: list(agents.WORKFLOWS).index(r["workflow"]))
        return {"scored": scored, "tally": list(tally.values()), "flagged": flagged,
                "agents": [{**r, "title": agents.WORKFLOWS[r["workflow"]], "checks": json.loads(r["checks"])} for r in rows],
                "scenarios": evals.run_scenarios(cfg), "hunar_eval_connected": evals.HUNAR_EVAL_CONNECTED}

    # ---- changing things -----------------------------------------------------------------

    def import_sheet(filename: str, data: bytes) -> dict:
        try:
            sheet = leads.parse(filename, data, cfg.default_language,
                                {r["phone"] for r in db.all("SELECT phone FROM leads")},
                                {r["phone"] for r in db.all("SELECT phone FROM suppressed")})
        except leads.SheetError as exc:
            raise HTTPException(400, str(exc))
        with db.tx():
            for l in sheet.leads:
                lead_id = db.run("""INSERT INTO leads(name,phone,language,area,source,extra,sim_persona,created_at)
                                    VALUES(?,?,?,?,?,?,?,?)""", l["name"], l["phone"], l["language"], l["area"], l["source"],
                                 json.dumps(l["extra"]), l["sim_persona"], config.now().isoformat(timespec="seconds"))
                engine.event(lead_id, f"Uploaded from {filename}")
        return {"file": filename, "added": len(sheet.leads), "rejected": sheet.rejected}

    @app.post("/api/leads/upload")
    async def upload(file: UploadFile = File(...)):
        data = await file.read(10_000_001)
        if len(data) > 10_000_000:
            raise HTTPException(400, "This file is larger than 10 MB.")
        return import_sheet(file.filename or "leads.xlsx", data)

    @app.post("/api/leads/sample")
    async def load_sample():
        if cfg.live:
            raise HTTPException(400, "The sample sheet is for simulated mode only. Its phone numbers are made up.")
        return import_sheet(SAMPLE.name, SAMPLE.read_bytes())

    @app.get("/api/sample.xlsx")
    async def sample():
        return FileResponse(SAMPLE, filename=SAMPLE.name)

    @app.put("/api/setup")
    async def save_setup(body: Setup):
        setup = {**body.model_dump(), "dates": sorted({d.isoformat() for d in body.dates})}
        if setup["dates"][-1] < config.now().date().isoformat():
            raise HTTPException(400, "Choose at least one visit day that is not in the past.")
        db.set("setup", setup)
        slots.save_setup(db, setup)
        return setup

    @app.post("/api/launch")
    async def launch():
        failing = [c["name"] for c in evals.run_scenarios(cfg) if not c["pass"]]
        if failing:
            raise HTTPException(409, f"Calling is blocked: {len(failing)} test scenarios fail. See Quality checks.")
        return engine.launch()

    @app.post("/api/pause")
    async def pause():
        db.set("paused", True)
        return {"paused": True}

    @app.post("/api/resume")
    async def resume():
        db.set("paused", False)
        engine.alert(None)
        return {"paused": False}

    @app.post("/api/confirmations")
    async def confirmations():
        return {"queued": engine.queue_confirmations(everyone=True)}

    @app.post("/api/test-call")
    async def test_call(body: TestLead):
        phone = leads.normalise_phone(body.phone)
        if not phone:
            raise HTTPException(400, "Enter a 10-digit Indian mobile number.")
        if db.one("SELECT 1 FROM suppressed WHERE phone=?", phone):
            raise HTTPException(400, "This number asked not to be called again.")
        if not cfg.number_allowed(phone):
            raise HTTPException(400, "Add this number to LIVE_NUMBERS first. Live mode only dials numbers on that list.")
        language = body.language if body.language in leads.LANGUAGES.values() else cfg.default_language
        lead = db.one("SELECT id FROM leads WHERE phone=?", phone)
        if lead:
            db.run("UPDATE leads SET name=?, language=? WHERE id=?", body.name, language, lead["id"])
        lead_id = lead["id"] if lead else db.run(
            "INSERT INTO leads(name,phone,language,source,created_at) VALUES(?,?,?,'Test call',?)",
            body.name, phone, language, config.now().isoformat(timespec="seconds"))
        engine.queue(lead_id, agents.SCREEN)
        engine.event(lead_id, "Test call requested")
        return {"id": lead_id}

    @app.post("/api/leads/{lead_id}/action")
    async def act(lead_id: int, body: Action):
        lead, t = lead_or_404(lead_id), config.now()
        if db.one("SELECT 1 FROM calls WHERE lead_id=? AND done=0", lead_id):
            raise HTTPException(409, "This candidate is on a call. Try again when it ends.")
        if body.action != "do_not_call" and lead["status"] == "DO_NOT_CALL":
            raise HTTPException(409, "This candidate asked not to be called again.")
        if body.action == "call_again":
            engine.queue(lead_id, agents.CONFIRM if slots.active(db, lead_id) else
                         agents.BOOK if lead["status"] == "QUALIFIED" else agents.SCREEN)
            engine.event(lead_id, "Recruiter asked for another call")
        elif body.action == "approve":
            db.run("UPDATE leads SET status='QUALIFIED', reason='Approved by recruiter', qualified_at=COALESCE(qualified_at,?) "
                   "WHERE id=?", t.isoformat(timespec="seconds"), lead_id)
            engine.queue(lead_id, agents.BOOK)
            engine.event(lead_id, "Recruiter approved; queued for a booking call")
        elif body.action == "book" and body.slot_id:
            if not slots.book(db, lead_id, body.slot_id, t):
                raise HTTPException(409, "That visit time is full. Choose another.")
            label = slots.label(slots.active(db, lead_id))
            db.run("UPDATE leads SET status='BOOKED', reason=?, next_workflow=NULL, next_at=NULL, "
                   "qualified_at=COALESCE(qualified_at,?) WHERE id=?", label, t.isoformat(timespec="seconds"), lead_id)
            engine.event(lead_id, f"Recruiter booked {label}")
        elif body.action == "cancel_visit":
            slots.release(db, lead_id)
            db.run("UPDATE leads SET status='CANCELLED', reason='Cancelled by recruiter', next_workflow=NULL WHERE id=?", lead_id)
            engine.event(lead_id, "Recruiter cancelled the visit")
        elif body.action == "do_not_call":
            slots.release(db, lead_id)
            db.run("INSERT OR IGNORE INTO suppressed(phone,at) VALUES(?,?)", lead["phone"], t.isoformat(timespec="seconds"))
            db.run("UPDATE leads SET status='DO_NOT_CALL', reason='Marked by recruiter', next_workflow=NULL WHERE id=?", lead_id)
            engine.event(lead_id, "Recruiter marked do not call")
        else:
            raise HTTPException(400, "Unknown action.")
        return {"ok": True}

    @app.post("/api/reset")
    async def reset():
        if db.one("SELECT 1 FROM calls WHERE done=0") and cfg.live:
            raise HTTPException(409, "Wait for the calls in progress to end first.")
        db.clear()
        engine.alert(None)
        db.set("paused", False)
        slots.save_setup(db, db.get("setup"))
        return {"ok": True}

    @app.get("/api/export.xlsx")
    async def export():
        book = Workbook()
        sheet = book.active
        sheet.title = "Candidates"
        sheet.append(["Name", "Phone", "Language", "Area", "Source", "Status", "Detail", "Visit", "Visit confirmed",
                      "Age", "Education", "Sales experience", "Calls made"])
        for l in db.all(f"""SELECT l.*, b.status booking, s.date, s.time,
                            (SELECT COUNT(*) FROM calls k WHERE k.lead_id=l.id) calls {LEADS_FROM} ORDER BY l.id"""):
            f = json.loads(l["facts"])
            sheet.append([l["name"], l["phone"], l["language"].title(), l["area"], l["source"],
                          l["status"].replace("_", " ").capitalize(), l["reason"], slots.label(l) if l["date"] else "",
                          "Yes" if l["booking"] == "CONFIRMED" else "", f.get("Age"), f.get("Education"),
                          f.get("Sales experience"), l["calls"]])
        visits = book.create_sheet("Visits")
        visits.append(["Date", "Time", "Name", "Phone", "Area", "Confirmed"])
        for v in db.all("""SELECT s.date, s.time, l.name, l.phone, l.area, b.status FROM bookings b JOIN slots s ON s.id=b.slot_id
                           JOIN leads l ON l.id=b.lead_id WHERE b.status IN ('BOOKED','CONFIRMED') ORDER BY s.date, s.time, l.name"""):
            visits.append([v["date"], v["time"], v["name"], v["phone"], v["area"], "Yes" if v["status"] == "CONFIRMED" else "Not yet"])
        for ws in book:
            ws.freeze_panes = "A2"
            for row in ws.iter_rows():
                for c in row:
                    if isinstance(c.value, str) and c.data_type == "f":
                        c.data_type = "s"  # uploaded text must never run as a formula
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = min(44, 3 + max(len(str(c.value or "")) for c in col))
        out = io.BytesIO()
        book.save(out)
        return Response(out.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="recruitment_{config.now():%Y-%m-%d}.xlsx"'})

    @app.post("/webhooks/hunar")
    async def webhook(request: Request):
        body = await request.body()
        if not signature_ok(cfg.api_key, body, request.headers.get("x-hunar-signature"),
                            request.headers.get("x-hunar-timestamp")):
            raise HTTPException(401, "Invalid signature")
        try:
            call_id = json.loads(body)["call_id"]
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, "Malformed payload")
        # The webhook is only a nudge: the loop re-reads the call from Hunar and acts on that, so
        # duplicate or out-of-order deliveries are harmless and this reply is immediate.
        db.run("UPDATE calls SET poll_at=? WHERE hunar_id=? AND done=0", config.now().isoformat(timespec="seconds"), str(call_id))
        return {"ok": True}

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
