from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path


class ResourceLogStore:
    """SQLite storage for the latest and historical resource extraction logs."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS resource_logs (
                    resource_name TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT '',
                    current_log TEXT NOT NULL DEFAULT '',
                    history_log TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL DEFAULT ''
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def append(self, resource_name: str, line: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO resource_logs(resource_name, status, current_log, history_log, updated_at)
                   VALUES (?, '', ?, '{}', ?)
                   ON CONFLICT(resource_name) DO UPDATE SET
                     current_log = resource_logs.current_log || excluded.current_log,
                     updated_at = excluded.updated_at""",
                (resource_name, line, timestamp),
            )

    def start(self, resource_name: str) -> tuple[str, str]:
        timestamp = datetime.now().strftime("%Y%m%d%H%M")
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT history_log FROM resource_logs WHERE resource_name = ?",
                (resource_name,),
            ).fetchone()
            history = json.loads(row["history_log"] if row else "{}")
            # Preserve both runs if two starts happen in the same minute.
            key = timestamp
            suffix = 2
            while key in history:
                key = f"{timestamp}_{suffix}"
                suffix += 1
            connection.execute(
                """INSERT INTO resource_logs(resource_name, status, current_log, history_log, updated_at)
                   VALUES (?, '', '', ?, ?)
                   ON CONFLICT(resource_name) DO UPDATE SET
                     status = '', current_log = '', updated_at = excluded.updated_at""",
                (resource_name, json.dumps(history, ensure_ascii=False), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
        return key, timestamp

    def finish(self, resource_name: str, history_key: str, log: str, status: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT history_log FROM resource_logs WHERE resource_name = ?", (resource_name,)
            ).fetchone()
            history = json.loads(row["history_log"] if row else "{}")
            history[history_key] = log
            connection.execute(
                """UPDATE resource_logs SET status = ?, history_log = ?, updated_at = ?
                   WHERE resource_name = ?""",
                (status, json.dumps(history, ensure_ascii=False), timestamp, resource_name),
            )

    def search(self, query: str = "") -> list[dict[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT resource_name, status, current_log, history_log, updated_at
                   FROM resource_logs WHERE resource_name LIKE ? ORDER BY updated_at DESC""",
                (f"%{query.strip()}%",),
            ).fetchall()
        return [dict(row) for row in rows]
