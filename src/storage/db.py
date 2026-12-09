"""Database persistence supporting PostgreSQL (Railway) and SQLite (local)."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row


class Database:
    """Unified lightweight repository over Postgres or SQLite."""

    def __init__(self, database_url: str = "", sqlite_path: Path | None = None) -> None:
        self.database_url = database_url.strip()
        self.is_postgres = self.database_url.startswith(("postgres://", "postgresql://"))
        self.sqlite_path = sqlite_path or Path("agent.db")
        if not self.is_postgres:
            self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[Any]:
        if self.is_postgres:
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn
                conn.commit()
        else:
            conn = sqlite3.connect(self.sqlite_path)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    def _ph(self, count: int = 1) -> str:
        token = "%s" if self.is_postgres else "?"
        return ", ".join([token] * count)

    def _p(self) -> str:
        return "%s" if self.is_postgres else "?"

    def _init_schema(self) -> None:
        id_col = "SERIAL PRIMARY KEY" if self.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        stmts = [
            f"""
            CREATE TABLE IF NOT EXISTS emails_processed (
                message_id TEXT PRIMARY KEY,
                sender TEXT NOT NULL,
                subject TEXT NOT NULL,
                category TEXT NOT NULL,
                action_taken TEXT NOT NULL,
                processed_at TIMESTAMP NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS hackathons (
                id {id_col},
                message_id TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                platform TEXT NOT NULL,
                registration_url TEXT NOT NULL,
                deadline TEXT,
                mode TEXT,
                team_rule TEXT,
                summary TEXT,
                status TEXT NOT NULL,
                notes TEXT,
                created_at TIMESTAMP NOT NULL,
                updated_at TIMESTAMP NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS applications (
                id {id_col},
                hackathon_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                status TEXT NOT NULL,
                confirmation_ref TEXT,
                error_message TEXT,
                applied_at TIMESTAMP NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS settings_kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
        ]
        with self._conn() as conn:
            for sql in stmts:
                conn.execute(sql)

    def set_kv(self, key: str, value: str) -> None:
        p = self._p()
        with self._conn() as conn:
            if self.is_postgres:
                conn.execute(
                    f"""
                    INSERT INTO settings_kv (key, value) VALUES ({p}, {p})
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                    """,
                    (key, value),
                )
            else:
                conn.execute(
                    f"INSERT OR REPLACE INTO settings_kv (key, value) VALUES ({p}, {p})",
                    (key, value),
                )

    def get_kv(self, key: str) -> str | None:
        p = self._p()
        with self._conn() as conn:
            row = conn.execute(f"SELECT value FROM settings_kv WHERE key = {p}", (key,)).fetchone()
            return str(row["value"]) if row else None

    def is_email_processed(self, message_id: str) -> bool:
        p = self._p()
        with self._conn() as conn:
            row = conn.execute(
                f"SELECT 1 FROM emails_processed WHERE message_id = {p}",
                (message_id,),
            ).fetchone()
            return row is not None

    def mark_email_processed(
        self,
        message_id: str,
        sender: str,
        subject: str,
        category: str,
        action_taken: str,
    ) -> None:
        p = self._p()
        now = datetime.now(timezone.utc)
        with self._conn() as conn:
            if self.is_postgres:
                conn.execute(
                    f"""
                    INSERT INTO emails_processed (message_id, sender, subject, category, action_taken, processed_at)
                    VALUES ({p}, {p}, {p}, {p}, {p}, {p})
                    ON CONFLICT (message_id) DO NOTHING
                    """,
                    (message_id, sender, subject, category, action_taken, now),
                )
            else:
                conn.execute(
                    f"""
                    INSERT OR IGNORE INTO emails_processed (message_id, sender, subject, category, action_taken, processed_at)
                    VALUES ({p}, {p}, {p}, {p}, {p}, {p})
                    """,
                    (message_id, sender, subject, category, action_taken, now.isoformat()),
                )

    def create_hackathon(
        self,
        message_id: str,
        title: str,
        platform: str,
        registration_url: str,
        deadline: str = "",
        mode: str = "",
        team_rule: str = "",
        summary: str = "",
        status: str = "pending_approval",
    ) -> int:
        p = self._p()
        now = datetime.now(timezone.utc)
        now_val: Any = now if self.is_postgres else now.isoformat()
        with self._conn() as conn:
            if self.is_postgres:
                row = conn.execute(
                    f"""
                    INSERT INTO hackathons
                    (message_id, title, platform, registration_url, deadline, mode, team_rule, summary, status, notes, created_at, updated_at)
                    VALUES ({self._ph(12)})
                    ON CONFLICT (message_id) DO UPDATE SET updated_at = EXCLUDED.updated_at
                    RETURNING id
                    """,
                    (message_id, title, platform, registration_url, deadline, mode, team_rule, summary, status, "", now_val, now_val),
                ).fetchone()
                return int(row["id"])
            cur = conn.execute(
                f"""
                INSERT OR IGNORE INTO hackathons
                (message_id, title, platform, registration_url, deadline, mode, team_rule, summary, status, notes, created_at, updated_at)
                VALUES ({self._ph(12)})
                """,
                (message_id, title, platform, registration_url, deadline, mode, team_rule, summary, status, "", now_val, now_val),
            )
            if cur.lastrowid:
                return int(cur.lastrowid)
            row = conn.execute(
                f"SELECT id FROM hackathons WHERE message_id = {p}",
                (message_id,),
            ).fetchone()
            return int(row["id"])

    def get_hackathon(self, hackathon_id: int) -> dict[str, Any] | None:
        p = self._p()
        with self._conn() as conn:
            row = conn.execute(f"SELECT * FROM hackathons WHERE id = {p}", (hackathon_id,)).fetchone()
            return dict(row) if row else None

    def update_hackathon_status(self, hackathon_id: int, status: str, notes: str = "") -> None:
        p = self._p()
        now = datetime.now(timezone.utc)
        now_val: Any = now if self.is_postgres else now.isoformat()
        with self._conn() as conn:
            conn.execute(
                f"UPDATE hackathons SET status = {p}, notes = {p}, updated_at = {p} WHERE id = {p}",
                (status, notes, now_val, hackathon_id),
            )

    def record_application(
        self,
        hackathon_id: int,
        platform: str,
        status: str,
        confirmation_ref: str = "",
        error_message: str = "",
    ) -> None:
        now = datetime.now(timezone.utc)
        now_val: Any = now if self.is_postgres else now.isoformat()
        with self._conn() as conn:
            conn.execute(
                f"""
                INSERT INTO applications (hackathon_id, platform, status, confirmation_ref, error_message, applied_at)
                VALUES ({self._ph(6)})
                """,
                (hackathon_id, platform, status, confirmation_ref, error_message, now_val),
            )

    def get_weekly_report_data(self, days: int = 7) -> dict[str, Any]:
        p = self._p()
        since = datetime.now(timezone.utc) - timedelta(days=days)
        since_val: Any = since if self.is_postgres else since.isoformat()
        with self._conn() as conn:
            emails = conn.execute(
                f"SELECT category, action_taken, COUNT(*) AS cnt FROM emails_processed WHERE processed_at >= {p} GROUP BY category, action_taken",
                (since_val,),
            ).fetchall()
            recent_hackathons = conn.execute(
                f"SELECT * FROM hackathons WHERE updated_at >= {p} ORDER BY updated_at DESC",
                (since_val,),
            ).fetchall()
            all_applied = conn.execute(
                "SELECT * FROM hackathons WHERE status = 'applied' ORDER BY updated_at DESC LIMIT 25"
            ).fetchall()
            pending = conn.execute(
                "SELECT * FROM hackathons WHERE status IN ('pending_approval', 'needs_manual') ORDER BY created_at DESC"
            ).fetchall()

        return {
            "email_stats": [dict(r) for r in emails],
            "recent_hackathons": [dict(r) for r in recent_hackathons],
            "all_applied": [dict(r) for r in all_applied],
            "pending": [dict(r) for r in pending],
        }
