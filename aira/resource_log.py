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
                    monitor_directory TEXT NOT NULL DEFAULT '',
                    resource_name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT '',
                    current_log TEXT NOT NULL DEFAULT '',
                    history_log TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (monitor_directory, resource_name)
                )"""
            )
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(resource_logs)")}
            if "monitor_directory" not in columns:
                connection.execute(
                    "ALTER TABLE resource_logs ADD COLUMN monitor_directory TEXT NOT NULL DEFAULT ''"
                )
                connection.execute(
                    "CREATE TABLE resource_logs_v2 ("
                    "monitor_directory TEXT NOT NULL DEFAULT '', resource_name TEXT NOT NULL, "
                    "status TEXT NOT NULL DEFAULT '', current_log TEXT NOT NULL DEFAULT '', "
                    "history_log TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL DEFAULT '', "
                    "PRIMARY KEY (monitor_directory, resource_name))"
                )
                connection.execute(
                    "INSERT INTO resource_logs_v2 SELECT monitor_directory, resource_name, status, "
                    "current_log, history_log, updated_at FROM resource_logs"
                )
                connection.execute("DROP TABLE resource_logs")
                connection.execute("ALTER TABLE resource_logs_v2 RENAME TO resource_logs")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def append(self, monitor_directory: str, resource_name: str, line: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO resource_logs(monitor_directory, resource_name, status, current_log, history_log, updated_at)
                   VALUES (?, ?, '', ?, '{}', ?)
                   ON CONFLICT(monitor_directory, resource_name) DO UPDATE SET
                     current_log = resource_logs.current_log || excluded.current_log,
                     updated_at = excluded.updated_at""",
                (monitor_directory, resource_name, line, timestamp),
            )

    def start(self, monitor_directory: str, resource_name: str) -> tuple[str, str]:
        timestamp = datetime.now().strftime("%Y%m%d%H%M")
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT history_log FROM resource_logs WHERE monitor_directory = ? AND resource_name = ?",
                (monitor_directory, resource_name),
            ).fetchone()
            history = json.loads(row["history_log"] if row else "{}")
            # Preserve both runs if two starts happen in the same minute.
            key = timestamp
            suffix = 2
            while key in history:
                key = f"{timestamp}_{suffix}"
                suffix += 1
            connection.execute(
                """INSERT INTO resource_logs(monitor_directory, resource_name, status, current_log, history_log, updated_at)
                   VALUES (?, ?, '', '', ?, ?)
                   ON CONFLICT(monitor_directory, resource_name) DO UPDATE SET
                     status = '', current_log = '', updated_at = excluded.updated_at""",
                (monitor_directory, resource_name, json.dumps(history, ensure_ascii=False), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
        return key, timestamp

    def finish(self, monitor_directory: str, resource_name: str, history_key: str, log: str, status: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT history_log FROM resource_logs WHERE monitor_directory = ? AND resource_name = ?",
                (monitor_directory, resource_name),
            ).fetchone()
            history = json.loads(row["history_log"] if row else "{}")
            history[history_key] = log
            connection.execute(
                """UPDATE resource_logs SET status = ?, history_log = ?, updated_at = ?
                   WHERE monitor_directory = ? AND resource_name = ?""",
                (status, json.dumps(history, ensure_ascii=False), timestamp, monitor_directory, resource_name),
            )

    def search(self, query: str = "") -> list[dict[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT monitor_directory, resource_name, status, current_log, history_log, updated_at
                   FROM resource_logs WHERE resource_name LIKE ? OR monitor_directory LIKE ? ORDER BY updated_at DESC""",
                (f"%{query.strip()}%", f"%{query.strip()}%"),
            ).fetchall()
        return [dict(row) for row in rows]

    def get(self, monitor_directory: str, resource_name: str) -> dict[str, str] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT monitor_directory, resource_name, status, current_log, history_log, updated_at "
                "FROM resource_logs WHERE monitor_directory = ? AND resource_name = ?",
                (monitor_directory, resource_name),
            ).fetchone()
        return dict(row) if row else None
