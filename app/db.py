"""SQLite storage. One small file, no ORM."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  phone TEXT NOT NULL UNIQUE,
  language TEXT NOT NULL,
  area TEXT, source TEXT,
  extra TEXT NOT NULL DEFAULT '{}',
  sim_persona TEXT,
  status TEXT NOT NULL DEFAULT 'NEW',
  reason TEXT NOT NULL DEFAULT '',
  facts TEXT NOT NULL DEFAULT '{}',
  next_workflow TEXT, next_at TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  reached_at TEXT, qualified_at TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slots (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL, time TEXT NOT NULL,
  capacity INTEGER NOT NULL,
  open INTEGER NOT NULL DEFAULT 1,
  UNIQUE(date, time)
);
CREATE TABLE IF NOT EXISTS bookings (
  id INTEGER PRIMARY KEY,
  lead_id INTEGER NOT NULL REFERENCES leads(id),
  slot_id INTEGER NOT NULL REFERENCES slots(id),
  status TEXT NOT NULL,              -- BOOKED, CONFIRMED, RELEASED
  confirm_called INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
-- One active booking per candidate, enforced by the database.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_booking
  ON bookings(lead_id) WHERE status IN ('BOOKED','CONFIRMED');
CREATE TABLE IF NOT EXISTS calls (
  id INTEGER PRIMARY KEY,
  lead_id INTEGER NOT NULL REFERENCES leads(id),
  workflow TEXT NOT NULL,
  attempt INTEGER NOT NULL,
  request_id TEXT NOT NULL UNIQUE,
  hunar_id TEXT UNIQUE,
  agent_id TEXT,
  status TEXT NOT NULL,
  offered TEXT NOT NULL DEFAULT '[]',
  detail TEXT NOT NULL DEFAULT '{}',
  outcome TEXT,
  checks TEXT,
  done INTEGER NOT NULL DEFAULT 0,
  poll_at TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
  workflow TEXT NOT NULL, language TEXT NOT NULL,
  hunar_id TEXT NOT NULL, spec_hash TEXT NOT NULL,
  name TEXT NOT NULL, prompt TEXT, checks TEXT NOT NULL,
  PRIMARY KEY (workflow, language)
);
CREATE TABLE IF NOT EXISTS suppressed (phone TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, lead_id INTEGER NOT NULL, at TEXT NOT NULL, text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)

    def all(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        row = self.conn.execute(sql, args).fetchone()
        return dict(row) if row else None

    def run(self, sql: str, *args) -> int:
        cur = self.conn.execute(sql, args)
        return cur.lastrowid if sql.lstrip().upper().startswith("INSERT") else cur.rowcount

    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    def get(self, key: str, default=None):
        row = self.one("SELECT value FROM kv WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value) -> None:
        self.run("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 key, json.dumps(value))

    def clear(self) -> None:
        """Remove candidates and visits. Agents, settings and the do-not-call list stay."""
        with self.tx():
            for table in ("events", "calls", "bookings", "slots", "leads"):
                self.conn.execute(f"DELETE FROM {table}")
