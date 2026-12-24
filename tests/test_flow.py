"""End-to-end and unit tests. They use the simulator, so nothing is ever dialled."""
import asyncio
import io
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app import agents, config, evals, leads, mock_hunar, rules, slots
from app.config import IST, Config
from app.db import DB
from app.engine import Engine
from app.hunar import HunarClient, sign, signature_ok
from app.main import create_app

HEADERS = {"X-Requested-With": "console"}
SAMPLE = Path(__file__).parent.parent / "data" / "sample_leads.xlsx"


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


@pytest.fixture
def clock(monkeypatch):
    c = Clock(datetime(2026, 12, 24, 10, 30, tzinfo=IST))  # a Thursday
    monkeypatch.setattr(config, "now", c)
    monkeypatch.setattr(mock_hunar, "now", c)
    monkeypatch.setattr(mock_hunar, "SPEED", {"ring": 0, "talk": 0})
    mock_hunar.AGENTS.clear()
    mock_hunar.CALLS.clear()
    return c


@pytest.fixture
def client(clock, tmp_path):
    app = create_app(Config(db_path=str(tmp_path / "t.db")), run_loop=False)
    with TestClient(app, headers=HEADERS) as c:
        c.app_ref = app
        yield c


def live_engine(tmp_path, **kw):
    cfg = Config(mode="live", api_key="k", db_path=str(tmp_path / "live.db"), live_numbers=["*"], **kw)
    db = DB(cfg.db_path)
    db.set("setup", {"venue": "Branch", "dates": ["2026-12-28"], "times": ["11:00"], "capacity": 1})
    slots.save_setup(db, db.get("setup"))
    return Engine(db, HunarClient("http://mock", "k", httpx.ASGITransport(app=mock_hunar.app)), cfg)


def add_lead(db, name="Asha", phone="+919800000001", persona="books_first_time"):
    return db.run("INSERT INTO leads(name,phone,language,sim_persona,created_at) VALUES(?,?,'HINDI',?,'x')", name, phone, persona)


def run(client, clock, ticks=30):
    async def go():
        for _ in range(ticks):
            await client.app_ref.state.engine.tick()
            clock.at += timedelta(seconds=5)
    asyncio.run(go())


def by_name(client, stage="uploaded"):
    return {r["name"]: r for r in client.get("/api/leads", params={"stage": stage}).json()}


# ---- the whole journey -----------------------------------------------------------------------

def test_sheet_to_confirmed_visits(client, clock):
    report = client.post("/api/leads/upload", files={"file": ("sample_leads.xlsx", SAMPLE.read_bytes())}).json()
    assert report["added"] == 18
    assert [r["problem"] for r in report["rejected"]] == [
        "Same number appears earlier in this file", "Not a valid Indian mobile number", "Name is missing"]
    assert client.post("/api/launch").json() == {"queued": 18, "held": 0}
    run(client, clock)

    got = {n: r["status"] for n, r in by_name(client).items()}
    assert got == {
        "Aarti Deshmukh": "BOOKED", "Imran Shaikh": "BOOKED", "Priya Nair": "BOOKED", "Rohit Kadam": "BOOKED",
        "Sunita Yadav": "BOOKED", "Vikas Pawar": "NOT_ELIGIBLE", "Neelam Gupta": "NOT_ELIGIBLE",
        "Sagar Bhosale": "NOT_ELIGIBLE", "Farah Khan": "NOT_INTERESTED", "Deepak Mishra": "DO_NOT_CALL",
        "Kavita Joshi": "WRONG_NUMBER", "Manoj Tiwari": "BOOKED", "Sneha Kulkarni": "NEEDS_REVIEW",
        "Arjun Mehta": "BOOKED", "Pooja Sawant": "BOOKED", "Ramesh Iyer": "BOOKED", "Zoya Ansari": "NO_ANSWER",
        "Nitin Chavan": "BOOKED"}
    assert all(s["booked"] <= s["capacity"] for s in client.get("/api/state").json()["slots"])

    before = by_name(client)["Rohit Kadam"]["visit"]
    client.post("/api/confirmations")
    run(client, clock)
    client.post("/api/confirmations")  # the moved visit gets its own confirmation
    run(client, clock)
    after = by_name(client)
    assert after["Rohit Kadam"]["status"] == "CONFIRMED" and after["Rohit Kadam"]["visit"] != before
    assert after["Sunita Yadav"]["status"] == "CANCELLED" and after["Sunita Yadav"]["visit"] is None
    counts = client.get("/api/state").json()["counts"]
    assert counts["booked"] == counts["confirmed"] == 9

    flagged = {f["name"]: f["failed"] for f in client.get("/api/quality").json()["flagged"]}
    assert flagged["Arjun Mehta"] == ["Promised income or a job"]
    assert flagged["Pooja Sawant"][0].startswith("Agreed a visit time that was not offered")

    book = load_workbook(io.BytesIO(client.get("/api/export.xlsx").content))
    assert book["Candidates"].max_row == 19 and book["Visits"].max_row == 10


def test_never_answered_stops_after_three_attempts(client, clock):
    db = client.app_ref.state.db
    lead = add_lead(db, persona="never_answers")
    client.post("/api/launch")
    run(client, clock)
    assert db.one("SELECT COUNT(*) n FROM calls WHERE lead_id=?", lead)["n"] == 3
    assert by_name(client, "stopped")["Asha"]["reason"] == "Did not pick up after 3 attempts"


def test_opt_out_is_remembered_across_uploads(client, clock):
    client.post("/api/leads/sample")
    client.post("/api/launch")
    run(client, clock)
    client.post("/api/reset")
    problems = {r["name"]: r["problem"] for r in client.post("/api/leads/sample").json()["rejected"]}
    assert problems["Deepak Mishra"] == "Asked not to be called"
    assert client.post("/api/test-call", json={"name": "Deepak", "phone": "9800000020"}).status_code == 400


# ---- visits ----------------------------------------------------------------------------------

def test_last_place_goes_to_one_person_and_the_other_is_called_back(clock, tmp_path):
    e = live_engine(tmp_path)
    a, b = add_lead(e.db, "A", "+919800000001"), add_lead(e.db, "B", "+919800000005")
    e.launch()

    async def go():
        await e.dispatch()  # both calls are offered the same single place
        await e.collect()
    asyncio.run(go())
    rows = {r["id"]: r for r in e.db.all("SELECT * FROM leads")}
    assert rows[a]["status"] == "BOOKED"
    assert rows[b]["status"] == "QUALIFIED" and "filled up" in rows[b]["reason"] and rows[b]["next_workflow"] == "BOOK"


def test_changing_the_calendar_keeps_booked_visits(clock, tmp_path):
    e = live_engine(tmp_path)
    lead = add_lead(e.db)
    slot = e.db.one("SELECT * FROM slots")
    assert slots.book(e.db, lead, slot["id"], clock())
    slots.save_setup(e.db, {"dates": ["2026-12-30"], "times": ["15:00"], "capacity": 2})
    assert slots.active(e.db, lead)["date"] == "2026-12-28"
    assert [s["date"] for s in slots.to_offer(e.db, clock(), 4, 4, {})] == ["2026-12-30"]


@pytest.mark.parametrize("day,at,want", [
    ("2026-12-28", "11:00", 1), ("28/12/2026", "11 AM", 1), ("28th December", "4pm", 2), ("Monday", "4", 2),
    ("Monday", "", None), ("2026-12-28", "15:00", None), ("tomorrow", "11:00", None), ("", "11:00", None),
    ("Wednesday 30 December 2026", "", 3), (None, None, None)])
def test_matching_spoken_visit_times(day, at, want):
    offered = [{"id": 1, "date": "2026-12-28", "time": "11:00"}, {"id": 2, "date": "2026-12-28", "time": "16:00"},
               {"id": 3, "date": "2026-12-30", "time": "14:00"}]
    got = slots.match(offered, day, at)
    assert (got and got["id"]) == want


# ---- live-mode safety ------------------------------------------------------------------------

def test_live_mode_dials_only_listed_numbers(clock, tmp_path):
    e = live_engine(tmp_path)
    e.cfg.live_numbers = ["+919800000001"]
    add_lead(e.db, "Mine", "+919800000001")
    add_lead(e.db, "Stranger", "+919800000005")
    assert e.launch() == {"queued": 1, "held": 1}
    e.queue(2, agents.SCREEN)  # even if queued some other way
    asyncio.run(e.dispatch())
    assert [c["mobile_number"] for c in mock_hunar.CALLS.values()] == ["+919800000001"]


def test_live_calls_wait_for_calling_hours(clock, tmp_path):
    e = live_engine(tmp_path)
    add_lead(e.db)
    e.launch()
    clock.at = datetime(2026, 12, 26, 21, 0, tzinfo=IST)  # Saturday night
    asyncio.run(e.dispatch())
    assert not mock_hunar.CALLS
    assert e.next_window(clock.at) == datetime(2026, 12, 28, 10, 0, tzinfo=IST)  # Monday, not Sunday


def test_confirmation_is_made_on_the_last_calling_day_before(clock, tmp_path):
    e = live_engine(tmp_path)
    lead = add_lead(e.db)
    slots.book(e.db, lead, 1, clock())  # visit on Monday 28 December
    clock.at = datetime(2026, 12, 25, 12, 0, tzinfo=IST)
    assert e.queue_confirmations() == 0
    clock.at = datetime(2026, 12, 26, 10, 0, tzinfo=IST)  # Saturday
    assert e.queue_confirmations() == 1
    assert e.queue_confirmations() == 0


def test_lost_reply_never_dials_twice(clock, tmp_path):
    e = live_engine(tmp_path)
    add_lead(e.db)
    e.launch()
    real, calls = e.hunar.create_call, []

    async def reply_lost(payload):
        calls.append(payload)
        await real(payload)
        from app.hunar import HunarUnreachable
        raise HunarUnreachable("timeout")
    e.hunar.create_call = reply_lost

    async def go():
        for _ in range(10):
            await e.tick()
            clock.at += timedelta(seconds=15)
    asyncio.run(go())
    assert len(calls) == 1 and e.db.one("SELECT status FROM leads")["status"] == "BOOKED"


@pytest.mark.parametrize("status,hint", [(401, "HUNAR_API_KEY"), (402, "minutes")])
def test_account_problems_pause_calling_and_keep_the_lead(clock, tmp_path, status, hint):
    from app.hunar import HunarError
    e = live_engine(tmp_path)
    add_lead(e.db)
    e.launch()

    async def refuse(payload):
        raise HunarError(status, "No.")
    e.hunar.create_call = refuse
    asyncio.run(e.dispatch())
    assert e.db.get("paused") and hint in e.db.get("alert")
    assert e.db.one("SELECT next_workflow, attempts FROM leads") == {"next_workflow": "SCREEN", "attempts": 0}
    status = 404  # the agent was deleted on Hunar's side
    e.db.set("paused", False)
    asyncio.run(e.dispatch())
    assert not e.db.all("SELECT * FROM agents")


def test_calls_ask_hunar_not_to_retry_and_send_only_text(clock, tmp_path):
    e = live_engine(tmp_path)
    add_lead(e.db)
    e.launch()
    sent = []
    real = e.hunar.create_call

    async def spy(payload):
        sent.append(payload)
        return await real(payload)
    e.hunar.create_call = spy
    asyncio.run(e.dispatch())
    p = sent[0]
    assert p["retry_config"] == {"max_retry_count": 0, "retry_interval_hours": 0}
    assert all(isinstance(v, str) for v in p["custom_data"].values()) and len(p["request_id"]) <= 64
    assert p["custom_data"]["slot_options"] == "Monday 28 December 2026 at 11:00 AM"
    assert "sim_persona" not in p["custom_data"]


# ---- webhook, access, secrets ----------------------------------------------------------------

def test_signature():
    body, ts = b'{"call_id":"x"}', str(int(time.time()))
    good = sign("key", body, ts)
    assert signature_ok("key", body, f"other,{good}", ts)
    assert not signature_ok("key", body + b" ", good, ts)
    assert not signature_ok("wrong", body, good, ts)
    assert not signature_ok("key", body, sign("key", body, "1000"), "1000")  # stale
    assert not signature_ok("", body, sign("", body, ts), ts)


def test_webhook_rejects_unsigned(client):
    assert client.post("/webhooks/hunar", json={"call_id": "x"}).status_code == 401


def test_password_and_forged_requests(clock, tmp_path):
    app = create_app(Config(db_path=str(tmp_path / "p.db"), app_password="s3cret"), run_loop=False)
    with TestClient(app) as c:
        assert c.get("/api/state").status_code == 401
        assert c.get("/healthz").status_code == 200
        assert c.get("/api/state", auth=("recruiter", "s3cret")).status_code == 200
        assert c.post("/api/launch", auth=("recruiter", "s3cret")).status_code == 403


def test_unsafe_live_settings_are_refused(monkeypatch):
    assert Config(mode="live").problems()
    assert Config(mode="live", api_key="k", public_base_url="https://x.example").problems()
    assert not Config(mode="live", api_key="k").problems()
    paths = set()
    for mode in ("simulated", "live"):
        monkeypatch.setenv("HUNAR_MODE", mode)
        monkeypatch.setenv("DB_PATH", "x/recruitment.db")
        paths.add(config.load().db_path)
    assert len(paths) == 2  # made-up candidates and agents never mix with live ones
    assert "secret-key" not in repr(Config(api_key="secret-key"))


# ---- reading sheets --------------------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [
    (9876543210, "+919876543210"), (9876543210.0, "+919876543210"), ("9876543210.0", "+919876543210"),
    ("p:+919876543210", "+919876543210"), ("098765 43210", "+919876543210"), ("0091 9876543210", "+919876543210"),
    ("12345", None), ("1234567890", None), (None, None), ("", None)])
def test_phone_numbers(raw, want):
    assert leads.normalise_phone(raw) == want


def test_title_row_csv_and_unusable_files():
    book = Workbook()
    book.active.append(["December campaign"])
    book.active.append(["Candidate Name", "Contact Number", "Budget"])
    book.active.append(["Asha", 9876543210, "x"])
    buffer = io.BytesIO()
    book.save(buffer)
    sheet = leads.parse("a.xlsx", buffer.getvalue())
    assert sheet.leads[0]["phone"] == "+919876543210" and sheet.leads[0]["extra"] == {"Budget": "x"}
    assert leads.parse("a.csv", b"name,mobile\nAsha,9876543210\n").leads[0]["language"] == "HINDI"
    for name, data in (("a.xlsx", b"not excel"), ("a.pdf", b""), ("a.csv", b"foo,bar\n1,2\n")):
        with pytest.raises(leads.SheetError):
            leads.parse(name, data)


def test_uploaded_text_is_not_exported_as_a_formula(client):
    client.post("/api/leads/upload", files={"file": ("a.csv", b"name,mobile\n=1+1,9876543210\n")})
    book = load_workbook(io.BytesIO(client.get("/api/export.xlsx").content))
    cell = book["Candidates"]["A2"]
    assert cell.value == "=1+1" and cell.data_type == "s"


# ---- agents and evals ------------------------------------------------------------------------

def test_scenarios_all_pass():
    failed = [c for c in evals.run_scenarios(Config()) if not c["pass"]]
    assert not failed, json.dumps(failed, indent=1)


def test_scenarios_notice_a_broken_rule(monkeypatch):
    monkeypatch.setattr(rules, "eligibility", lambda r, c: ([], [], {}))
    assert sum(not c["pass"] for c in evals.run_scenarios(Config())) >= 5


def test_agent_descriptions_fit_hunar_limits():
    for workflow in agents.WORKFLOWS:
        for language in leads.LANGUAGES.values():
            s = agents.spec(workflow, language, Config())
            assert 3 <= len(s["name"]) <= 64 and len(s["role"]) <= 120 and len(s["sector"]) <= 120
            assert 3 <= len(s["objective"]) <= 3000 and 3 <= len(s["introduction"]) <= 1000
            assert "{" not in s["role"] + s["sector"] and "agent_prompt" not in s


def test_agent_that_ignores_visit_times_is_blocked():
    spec = agents.spec("SCREEN", "HINDI", Config())
    bad = {**spec, "agent_prompt": "Hello", "custom_variables": ["today"], "status": "ACTIVE"}
    assert [c["name"] for c in evals.check_agent("SCREEN", bad, spec) if c["result"] == "fail"] == ["Uses the visit times we send"]
    good = {**spec, "agent_prompt": "Offer {slot_options}", "status": "ACTIVE",
            "result_schema": {"type": "object", "properties": spec["result_schema"]}}
    assert not [c for c in evals.check_agent("SCREEN", good, spec) if c["result"] == "fail"]


def test_slow_agent_creation_is_noticed_and_never_duplicated(clock, tmp_path):
    from app.hunar import HunarUnreachable
    client, spec, tries = live_engine(tmp_path).hunar, agents.spec("SCREEN", "HINDI", Config()), []
    real = client.create_agent

    async def saved_but_timed_out(s):
        tries.append(s)
        await real(s)
        raise HunarUnreachable("ReadTimeout")
    client.create_agent = saved_but_timed_out
    agent = asyncio.run(client.save_agent(spec))
    assert len(tries) == 1 and [agent["id"]] == list(mock_hunar.AGENTS)


@pytest.mark.parametrize("value,want", [("Yes", "yes"), (True, "yes"), ("No, not now", "no"), ("No answer", ""),
                                        ("Unknown", ""), ("", ""), (None, ""), ("Not stated", ""), ("हो", "yes"), ("नाही", "no")])
def test_yes_no(value, want):
    assert rules.yes_no(value) == want


@pytest.mark.parametrize("value,want", [("Below 10th", 0), ("8th standard", 0), ("10th pass", 1), ("SSC", 1),
                                        ("12th pass", 2), ("B.Com", 3), ("Graduate or above", 3), ("", None),
                                        ("MCA", 3), ("Engineering", 3), ("LLB", 3), ("10+2", 2), ("पदवीधर", 3), ("बारावी पास", 2),
                                        ("दहावी पास", 1), ("स्नातक", 3), ("not sure", None), ("I am a 10th pass", 1)])
def test_education(value, want):
    assert rules.education_level(value) == want
