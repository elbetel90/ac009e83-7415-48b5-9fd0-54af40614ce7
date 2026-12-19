"""A small durable store: effects once, events once, decisions and the ledger."""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _loads(text, default=None):
    if text is None:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _dumps(value):
    try:
        return json.dumps(value, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return json.dumps(str(value))


class Store(object):
    def __init__(self, path=None):
        self.path = path
        if path:
            parent = os.path.dirname(os.path.abspath(path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            self._conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA busy_timeout=30000")
            except sqlite3.DatabaseError:
                pass
        else:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._create()

    def _create(self):
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS effects (
                    idempotency_key TEXT PRIMARY KEY,
                    amount_cents INTEGER NOT NULL DEFAULT 0,
                    action TEXT NOT NULL DEFAULT '',
                    meta TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    event_key TEXT PRIMARY KEY,
                    result TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS decisions (
                    ticket_id TEXT PRIMARY KEY,
                    data TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kv (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket_id TEXT,
                    action TEXT NOT NULL,
                    target TEXT,
                    amount_cents INTEGER NOT NULL DEFAULT 0,
                    data TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    data TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # effects
    # ------------------------------------------------------------------
    def add_effect(self, idempotency_key, amount_cents=0, action="", meta=None):
        key = str(idempotency_key)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM effects WHERE idempotency_key = ?", (key,)).fetchone()
            if row is not None:
                return self._effect_row(row)
            now = _now()
            self._conn.execute(
                "INSERT INTO effects (idempotency_key, amount_cents, action, meta, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (key, int(amount_cents or 0), str(action or ""), _dumps(meta or {}), now))
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM effects WHERE idempotency_key = ?", (key,)).fetchone()
            return self._effect_row(row)

    def _effect_row(self, row):
        if row is None:
            return None
        return {
            "idempotency_key": row["idempotency_key"],
            "amount_cents": row["amount_cents"],
            "action": row["action"],
            "meta": _loads(row["meta"], {}),
            "created_at": row["created_at"],
        }

    def effect(self, idempotency_key):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM effects WHERE idempotency_key = ?",
                (str(idempotency_key),)).fetchone()
            return self._effect_row(row)

    def has_effect(self, idempotency_key):
        return self.effect(idempotency_key) is not None

    def all_effects(self):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM effects ORDER BY created_at").fetchall()
            return [self._effect_row(row) for row in rows]

    # ------------------------------------------------------------------
    # inbound events
    # ------------------------------------------------------------------
    def get_event(self, event_key):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE event_key = ?", (str(event_key),)).fetchone()
            if row is None:
                return None
            return {
                "event_key": row["event_key"],
                "result": _loads(row["result"], None),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }

    def event_result(self, event_key):
        event = self.get_event(event_key)
        return event["result"] if event else None

    def save_event(self, event_key, result):
        now = _now()
        with self._lock:
            row = self._conn.execute(
                "SELECT event_key FROM events WHERE event_key = ?", (str(event_key),)).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO events (event_key, result, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)", (str(event_key), _dumps(result), now, now))
            else:
                self._conn.execute(
                    "UPDATE events SET result = ?, updated_at = ? WHERE event_key = ?",
                    (_dumps(result), now, str(event_key)))
            self._conn.commit()
        return result

    # ------------------------------------------------------------------
    # per-ticket decisions and key/value state
    # ------------------------------------------------------------------
    def save_decision(self, ticket_id, data):
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO decisions (ticket_id, data, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(ticket_id) DO UPDATE SET data = excluded.data, "
                "updated_at = excluded.updated_at",
                (str(ticket_id), _dumps(data), now))
            self._conn.commit()
        return data

    def get_decision(self, ticket_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM decisions WHERE ticket_id = ?", (str(ticket_id),)).fetchone()
            return _loads(row["data"], None) if row else None

    def set_value(self, key, value):
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (str(key), _dumps(value), now))
            self._conn.commit()
        return value

    def get_value(self, key, default=None):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM kv WHERE key = ?", (str(key),)).fetchone()
            return _loads(row["value"], default) if row else default

    # ------------------------------------------------------------------
    # action ledger for the weekly report
    # ------------------------------------------------------------------
    def add_action(self, ticket_id, action, target=None, amount_cents=0, data=None):
        with self._lock:
            self._conn.execute(
                "INSERT INTO actions (ticket_id, action, target, amount_cents, data, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (str(ticket_id or ""), str(action or ""), str(target or ""),
                 int(amount_cents or 0), _dumps(data or {}), _now()))
            self._conn.commit()

    def actions(self):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM actions ORDER BY id").fetchall()
            return [{
                "id": row["id"],
                "ticket_id": row["ticket_id"],
                "action": row["action"],
                "target": row["target"],
                "amount_cents": row["amount_cents"],
                "data": _loads(row["data"], {}),
                "created_at": row["created_at"],
            } for row in rows]

    def actions_for_week(self, week):
        week = str(week or "")
        result = []
        for action in self.actions():
            data = action.get("data") or {}
            if data.get("recorded_week") == week or data.get("affected_week") == week:
                result.append(action)
        return result

    # ------------------------------------------------------------------
    # approvals
    # ------------------------------------------------------------------
    def save_approval(self, approval_id, data):
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO approvals (approval_id, data, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(approval_id) DO UPDATE SET data = excluded.data, "
                "updated_at = excluded.updated_at",
                (str(approval_id), _dumps(data), now))
            self._conn.commit()
        return data

    def get_approval(self, approval_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM approvals WHERE approval_id = ?",
                (str(approval_id),)).fetchone()
            return _loads(row["data"], None) if row else None

    def all_approvals(self):
        with self._lock:
            rows = self._conn.execute("SELECT data FROM approvals").fetchall()
            return [_loads(row["data"], {}) for row in rows]

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
