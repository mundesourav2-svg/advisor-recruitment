"""The workflow engine: which lead is called next, by which agent, and what happens afterwards.

tick() runs every second: queue confirmations -> place due calls -> collect finished calls.
All state is in the database, so a restart picks up where it left off.
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timedelta

from . import agents, config, evals, rules, slots
from .agents import BOOK, CONFIRM, SCREEN
from .config import IST, WEEKDAYS, Config
from .db import DB
from .hunar import HunarClient, HunarError, HunarUnreachable

log = logging.getLogger("engine")
PRIORITY = {CONFIRM: 0, BOOK: 1, SCREEN: 2}
FINISHED = {"NOT_CONNECTED", "FAILED", "CANCELLED", "BALANCE_EXHAUSTED"}


def iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


class Engine:
    def __init__(self, db: DB, hunar: HunarClient, cfg: Config):
        self.db, self.hunar, self.cfg = db, hunar, cfg

    # ---- helpers -------------------------------------------------------------------------

    def event(self, lead_id: int, text: str) -> None:
        self.db.run("INSERT INTO events(lead_id,at,text) VALUES(?,?,?)", lead_id, iso(config.now()), text)

    def alert(self, text: str | None, pause: bool = False) -> None:
        self.db.set("alert", text)
        if pause:
            self.db.set("paused", True)

    def in_window(self, t: datetime) -> bool:
        if not self.cfg.live:
            return True  # nobody is really called
        return WEEKDAYS[t.weekday()] in self.cfg.call_days and self.cfg.window_start <= f"{t:%H:%M}" < self.cfg.window_end

    def next_window(self, t: datetime) -> datetime:
        while not self.in_window(t):
            opening = datetime.combine(t.date(), datetime.strptime(self.cfg.window_start, "%H:%M").time(), IST)
            t = opening if t < opening and WEEKDAYS[t.weekday()] in self.cfg.call_days else opening + timedelta(days=1)
        return t

    def retry_delay(self) -> timedelta:
        return timedelta(minutes=self.cfg.retry_minutes) if self.cfg.live else timedelta(seconds=4)

    def queue(self, lead_id: int, workflow: str, at: datetime | None = None, fresh: bool = True) -> None:
        """fresh=True starts a new round of attempts; False counts towards the current one."""
        self.db.run("UPDATE leads SET next_workflow=?, next_at=?, attempts=CASE WHEN ? THEN 0 ELSE attempts END WHERE id=?",
                    workflow, iso(at or config.now()), int(fresh), lead_id)

    # ---- main loop -----------------------------------------------------------------------

    async def tick(self) -> None:
        self.queue_confirmations()
        await self.dispatch()
        await self.collect()

    def queue_confirmations(self, everyone: bool = False) -> int:
        """Confirm visits on the last calling day before the visit, or all of them now if asked."""
        t, count = config.now(), 0
        for b in self.db.all("""SELECT b.id, b.lead_id, b.created_at, s.date, s.time FROM bookings b
                                JOIN slots s ON s.id=b.slot_id JOIN leads l ON l.id=b.lead_id
                                WHERE b.status='BOOKED' AND b.confirm_called=0 AND l.next_workflow IS NULL
                                AND NOT EXISTS (SELECT 1 FROM calls c WHERE c.lead_id=l.id AND c.done=0)"""):
            visit = slots.starts_at(b)
            if visit <= t:
                continue
            if not everyone:
                day = visit.date() - timedelta(days=1)
                while WEEKDAYS[day.weekday()] not in self.cfg.call_days:
                    day -= timedelta(days=1)
                booked_today = b["created_at"][:10] == t.date().isoformat()
                if t.date() < day or booked_today or visit - t < timedelta(hours=2):
                    continue
            self.db.run("UPDATE bookings SET confirm_called=1 WHERE id=?", b["id"])
            self.queue(b["lead_id"], CONFIRM)
            self.event(b["lead_id"], "Queued for a confirmation call")
            count += 1
        return count

    async def dispatch(self) -> None:
        t = config.now()
        if self.db.get("paused", False) or not self.in_window(t):
            return
        free = self.cfg.max_concurrent - self.db.one("SELECT COUNT(*) n FROM calls WHERE done=0")["n"]
        due = self.db.all("""SELECT * FROM leads l WHERE next_workflow IS NOT NULL AND next_at<=?
                             AND NOT EXISTS (SELECT 1 FROM calls c WHERE c.lead_id=l.id AND c.done=0)
                             ORDER BY next_at""", iso(t))
        due.sort(key=lambda l: PRIORITY[l["next_workflow"]])
        for lead in due[:max(0, free)]:
            if not await self.place_call(lead):
                return

    # ---- placing calls -------------------------------------------------------------------

    async def ensure_agent(self, workflow: str, language: str) -> dict:
        """Create or update the Hunar agent only when its description has changed."""
        spec = agents.spec(workflow, language, self.cfg)
        digest = agents.spec_hash(spec)
        row = self.db.one("SELECT * FROM agents WHERE workflow=? AND language=?", workflow, language)
        if row and row["spec_hash"] == digest and (self.cfg.live or await self._mock_has(row["hunar_id"])):
            return row
        agent = await self.hunar.save_agent(spec)
        checks = evals.check_agent(workflow, agent, spec)
        self.db.run("""INSERT INTO agents(workflow,language,hunar_id,spec_hash,name,prompt,checks) VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(workflow,language) DO UPDATE SET hunar_id=excluded.hunar_id, spec_hash=excluded.spec_hash,
                       name=excluded.name, prompt=excluded.prompt, checks=excluded.checks""",
                    workflow, language, agent["id"], digest, spec["name"], agent.get("agent_prompt"), json.dumps(checks))
        return self.db.one("SELECT * FROM agents WHERE workflow=? AND language=?", workflow, language)

    async def _mock_has(self, agent_id: str) -> bool:
        from .mock_hunar import AGENTS  # the simulator forgets its agents on restart
        return agent_id in AGENTS

    def pending_offers(self) -> dict[int, int]:
        return Counter(s["id"] for c in self.db.all("SELECT offered FROM calls WHERE done=0")
                       for s in json.loads(c["offered"]))

    async def place_call(self, lead: dict) -> bool:
        """Place one call. Returns False when dispatching should stop for now."""
        workflow, t = lead["next_workflow"], config.now()
        if not self.cfg.number_allowed(lead["phone"]):
            self.db.run("UPDATE leads SET next_workflow=NULL, reason=? WHERE id=?",
                        "Not called: number is not in LIVE_NUMBERS", lead["id"])
            return True
        offered = slots.to_offer(self.db, t, self.cfg.slots_per_call, self.cfg.min_notice_hours, self.pending_offers())
        if not offered and workflow != CONFIRM:
            self.alert("All visit times are full or too soon. Add more visit days, then resume calling.", pause=True)
            return False
        try:
            agent = await self.ensure_agent(workflow, lead["language"])
        except (HunarError, HunarUnreachable) as exc:
            self.alert(f"Could not set up the {agents.WORKFLOWS[workflow].lower()} agent. {exc}", pause=True)
            return False
        bad = [c["name"] for c in json.loads(agent["checks"]) if c["result"] == "fail"]
        if bad:
            self.alert(f"Calling is paused: agent '{agent['name']}' failed a check ({', '.join(bad)}).", pause=True)
            return False

        visit = slots.active(self.db, lead["id"])
        attempt = lead["attempts"] + 1
        n = self.db.one("SELECT COUNT(*) n FROM calls WHERE lead_id=?", lead["id"])["n"] + 1
        request_id = f"adv-{lead['id']}-{workflow.lower()}-{n}-{t:%y%m%d%H%M%S}"
        data = {"today": f"{t:%A} {t.day} {t:%B %Y}",
                "visit_venue": self.db.get("setup")["venue"],
                "slot_options": "; ".join(slots.label(s) for s in offered) or "no other times are open",
                "current_visit": slots.label(visit) if visit else "not booked yet"}
        if not self.cfg.live and lead["sim_persona"]:
            data["sim_persona"] = lead["sim_persona"]
        payload = {"agent_id": agent["hunar_id"], "callee_name": lead["name"], "mobile_number": lead["phone"],
                   "custom_data": data, "request_id": request_id, "timezone": "Asia/Kolkata",
                   # Retries are ours: a Hunar retry would repeat visit times that may have filled up.
                   "retry_config": {"max_retry_count": 0, "retry_interval_hours": 0}}
        if self.cfg.from_phone_number:
            payload["from_phone_number"] = self.cfg.from_phone_number
        if self.cfg.public_base_url:
            payload["callback_config"] = {"call_summary_callback_url": f"{self.cfg.public_base_url}/webhooks/hunar"}

        # Record the call before dialling, so a crash or lost reply can be reconciled.
        with self.db.tx():
            call_id = self.db.run("""INSERT INTO calls(lead_id,workflow,attempt,request_id,agent_id,status,offered,poll_at,created_at)
                                     VALUES(?,?,?,?,?,'PLACING',?,?,?)""", lead["id"], workflow, attempt, request_id,
                                  agent["hunar_id"], json.dumps(offered), iso(t), iso(t))
            self.db.run("UPDATE leads SET next_workflow=NULL, next_at=NULL, attempts=? WHERE id=?", attempt, lead["id"])
        self.event(lead["id"], f"{agents.WORKFLOWS[workflow]} call placed (attempt {attempt})")
        try:
            placed = await self.hunar.create_call(payload)
        except HunarUnreachable as exc:
            log.warning("Unsure whether call %s was placed: %s", request_id, exc)
            self.db.run("UPDATE calls SET poll_at=? WHERE id=?", iso(t + timedelta(seconds=60)), call_id)
            return False  # collect() looks it up by request_id before anything is redialled
        except HunarError as exc:
            self._not_placed(call_id, lead, workflow, exc)
            return exc.status == 422
        self.db.run("UPDATE calls SET hunar_id=?, status=? WHERE id=?", placed["id"], placed["status"], call_id)
        return True

    def _not_placed(self, call_id: int, lead: dict, workflow: str, exc: HunarError) -> None:
        self.db.run("UPDATE calls SET done=1, status='FAILED', outcome=? WHERE id=?", exc.message, call_id)
        self.event(lead["id"], f"Hunar did not accept the call: {exc.message}")
        if exc.status == 422:  # something about this lead
            self.db.run("UPDATE leads SET status='NEEDS_REVIEW', reason=? WHERE id=?", exc.message, lead["id"])
            return
        # Anything else affects every call, so stop and keep this lead in the queue.
        if exc.status == 404:  # the agent was deleted on Hunar: forget it, so resuming creates it again
            self.db.run("DELETE FROM agents WHERE workflow=? AND language=?", workflow, lead["language"])
        self.db.run("UPDATE leads SET next_workflow=?, next_at=?, attempts=attempts-1 WHERE id=?",
                    workflow, iso(config.now()), lead["id"])
        hint = {401: "Check HUNAR_API_KEY.", 402: "The Hunar plan has expired or is out of minutes."}.get(exc.status, "")
        self.alert(f"Calling is paused. Hunar said: {exc.message} {hint}".strip(), pause=True)

    # ---- collecting results --------------------------------------------------------------

    async def collect(self) -> None:
        t = config.now()
        for call in self.db.all("SELECT * FROM calls WHERE done=0 AND poll_at<=?", iso(t)):
            try:
                if call["hunar_id"]:
                    remote = await self.hunar.get_call(call["hunar_id"])
                else:
                    remote = await self.hunar.find_call(call["agent_id"], call["request_id"])
                    if remote is None:
                        self._never_placed(call)
                        continue
            except (HunarError, HunarUnreachable) as exc:
                log.warning("Could not read call %s: %s", call["request_id"], exc)
                self.db.run("UPDATE calls SET poll_at=? WHERE id=?", iso(t + timedelta(seconds=30)), call["id"])
                continue
            self.absorb(call, remote)

    def _never_placed(self, call: dict) -> None:
        self.db.run("UPDATE calls SET done=1, status='FAILED', outcome='Never reached Hunar' WHERE id=?", call["id"])
        self.db.run("UPDATE leads SET next_workflow=?, next_at=?, attempts=MAX(0,attempts-1) WHERE id=?",
                    call["workflow"], iso(config.now() + self.retry_delay()), call["lead_id"])

    def absorb(self, call: dict, remote: dict) -> None:
        """Store the latest state and, once the result is in, act on it exactly once."""
        t = config.now()
        wait = 60 if self.cfg.public_base_url else 10
        self.db.run("UPDATE calls SET hunar_id=?, status=?, detail=?, poll_at=? WHERE id=?", remote["id"], remote["status"],
                    json.dumps(remote), iso(t + timedelta(seconds=wait if self.cfg.live else 0)), call["id"])
        silent = remote.get("answered_by") == "MACHINE" or remote.get("engagement_status") == "NOT_ENGAGED"
        ready = remote["status"] in FINISHED or (remote["status"] == "COMPLETED" and (remote.get("result") or silent))
        if remote["status"] == "COMPLETED" and not ready and remote.get("ended_at"):
            ended = datetime.fromisoformat(remote["ended_at"].replace("Z", "+00:00"))
            ready = t - ended > timedelta(minutes=self.cfg.result_wait_minutes)
        if ready:
            self.finish(call, remote)

    def finish(self, call: dict, remote: dict) -> None:
        offered = json.loads(call["offered"])
        decision = rules.decide(call["workflow"], remote, offered, self.cfg)
        checks = evals.check_call(call["workflow"], remote, offered, self.cfg)
        if not self.db.run("UPDATE calls SET done=1, outcome=?, checks=? WHERE id=? AND done=0",
                           decision.reason, json.dumps(checks), call["id"]):
            return  # already handled
        lead = self.db.one("SELECT * FROM leads WHERE id=?", call["lead_id"])
        self.apply(lead, call["workflow"], decision, remote["status"])

    def apply(self, lead: dict, workflow: str, d: rules.Decision, call_status: str = "") -> None:
        t, lead_id = config.now(), lead["id"]
        if d.reached:
            self.db.run("UPDATE leads SET reached_at=COALESCE(reached_at,?) WHERE id=?", iso(t), lead_id)
        if d.facts:
            self.db.run("UPDATE leads SET facts=? WHERE id=?", json.dumps({**json.loads(lead["facts"]), **d.facts}), lead_id)
        if call_status == "BALANCE_EXHAUSTED":
            self.queue(lead_id, workflow, fresh=False)
            self.alert("Calling is paused: the Hunar account has no calling minutes left.", pause=True)
            return

        status, reason, soon = d.status, d.reason, False
        if status == "BOOKED" and not slots.book(self.db, lead_id, d.slot["id"], t):
            status, reason = "QUALIFIED", f"{slots.label(d.slot)} filled up during the call"
            d.follow_up, soon = BOOK, True
        if status in ("BOOKED", "QUALIFIED", "CONFIRMED"):
            self.db.run("UPDATE leads SET qualified_at=COALESCE(qualified_at,?) WHERE id=?", iso(t), lead_id)
        if status == "CONFIRMED":
            self.db.run("UPDATE bookings SET status='CONFIRMED' WHERE lead_id=? AND status='BOOKED'", lead_id)
        if status in ("CANCELLED", "DO_NOT_CALL", "WRONG_NUMBER", "NOT_INTERESTED") or (status == "QUALIFIED" and workflow == CONFIRM):
            slots.release(self.db, lead_id)
        if status == "DO_NOT_CALL":
            self.db.run("INSERT OR IGNORE INTO suppressed(phone,at) VALUES(?,?)", lead["phone"], iso(t))

        if status == "NO_ANSWER":
            again = lead["attempts"] < self.cfg.max_attempts
            if again:
                self.queue(lead_id, workflow, self.next_window(t + self.retry_delay()), fresh=False)
            reason += "" if again else f" after {lead['attempts']} attempts"
            if workflow != SCREEN:
                status = ""  # an unanswered follow-up does not undo what is already agreed
        elif d.follow_up:
            tries = self.db.one("SELECT COUNT(*) n FROM calls WHERE lead_id=? AND workflow=? AND status='COMPLETED'",
                                lead_id, d.follow_up)["n"]
            if tries >= self.cfg.max_attempts:
                status, reason = "NEEDS_REVIEW", f"{reason}. {tries} calls have not settled it"
            else:
                self.queue(lead_id, d.follow_up, self.callback_time(d.callback_at, t, soon))
        elif status:
            self.db.run("UPDATE leads SET next_workflow=NULL, next_at=NULL WHERE id=?", lead_id)

        if status:
            self.db.run("UPDATE leads SET status=?, reason=? WHERE id=?", status, reason, lead_id)
        else:
            self.db.run("UPDATE leads SET reason=? WHERE id=?", reason, lead_id)
        self.event(lead_id, reason if not status else f"{status.replace('_', ' ').capitalize()}: {reason}")

    def callback_time(self, text: str, t: datetime, soon: bool = False) -> datetime:
        """When to call back: the time they asked for if it is readable and within a week, else tomorrow.

        `soon` is for a visit time that filled up while they were choosing it.
        """
        if not self.cfg.live:
            return t + self.retry_delay()
        if soon:
            return self.next_window(t + timedelta(minutes=5))
        try:
            at = datetime.strptime(text.strip()[:16].replace("T", " "), "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        except ValueError:
            at = t + timedelta(hours=24)
        if not t < at < t + timedelta(days=7):
            at = t + timedelta(hours=24)
        return self.next_window(at)

    # ---- operator actions ----------------------------------------------------------------

    def launch(self) -> dict:
        rows = self.db.all("SELECT id, phone FROM leads WHERE status='NEW' AND next_workflow IS NULL")
        allowed = [r for r in rows if self.cfg.number_allowed(r["phone"])]
        for r in allowed:
            self.queue(r["id"], SCREEN)
            self.event(r["id"], "Queued for a screening call")
        self.alert(None)
        self.db.set("paused", False)
        return {"queued": len(allowed), "held": len(rows) - len(allowed)}
