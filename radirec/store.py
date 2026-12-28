"""SQLite によるキーワード・予約・メタ情報の永続化（スレッドセーフ）."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

from radirec.models import (
    SOURCE_MANUAL,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_RECORDED,
    STATUS_RECORDING,
    STATUS_SCHEDULED,
    Keyword,
    Program,
    Reservation,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS keywords (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT NOT NULL,
    station_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (word, station_id)
);
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id TEXT NOT NULL,
    station_name TEXT NOT NULL DEFAULT '',
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    title TEXT NOT NULL,
    performer TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    keyword_id INTEGER,
    file_path TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (station_id, start)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_RES_COLUMNS = (
    "id, station_id, station_name, start, end, title, performer, description, "
    "image_url, source, status, keyword_id, file_path, error"
)


def _row_to_reservation(row: sqlite3.Row) -> Reservation:
    return Reservation(
        id=row["id"],
        station_id=row["station_id"],
        station_name=row["station_name"],
        start=datetime.fromisoformat(row["start"]),
        end=datetime.fromisoformat(row["end"]),
        title=row["title"],
        performer=row["performer"],
        description=row["description"],
        image_url=row["image_url"],
        source=row["source"],
        status=row["status"],
        keyword_id=row["keyword_id"],
        file_path=row["file_path"],
        error=row["error"],
    )


class Store:
    def __init__(self, db_path: Path | str) -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _query(self, sql: str, params: Iterable[object] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    def _execute(self, sql: str, params: Iterable[object] = ()) -> sqlite3.Cursor:
        with self._lock, self._conn:
            return self._conn.execute(sql, tuple(params))

    # ---- keywords ----
    def add_keyword(self, word: str, station_id: str = "") -> Keyword:
        word = word.strip()
        if not word:
            raise ValueError("キーワードが空です")
        self._execute(
            "INSERT OR IGNORE INTO keywords (word, station_id, created_at) VALUES (?, ?, ?)",
            (word, station_id, datetime.now().isoformat()),
        )
        row = self._query(
            "SELECT id, word, station_id FROM keywords WHERE word = ? AND station_id = ?",
            (word, station_id),
        )[0]
        return Keyword(row["id"], row["word"], row["station_id"])

    def remove_keyword(self, keyword_id: int) -> bool:
        return self._execute("DELETE FROM keywords WHERE id = ?", (keyword_id,)).rowcount > 0

    def list_keywords(self) -> tuple[Keyword, ...]:
        rows = self._query("SELECT id, word, station_id FROM keywords ORDER BY id")
        return tuple(Keyword(r["id"], r["word"], r["station_id"]) for r in rows)

    # ---- reservations ----
    def add_reservation(
        self, program: Program, source: str, keyword_id: int | None = None
    ) -> tuple[Reservation, bool]:
        """予約を追加し (予約, 新規か) を返す.

        キーワード由来で既にキャンセル済みの番組は復活させない。手動予約は復活させる。
        """
        cursor = self._execute(
            "INSERT OR IGNORE INTO reservations (station_id, station_name, start, end, title, "
            "performer, description, image_url, source, status, keyword_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                program.station_id, program.station_name, program.start.isoformat(),
                program.end.isoformat(), program.title, program.performer,
                program.description, program.image_url, source, STATUS_SCHEDULED,
                keyword_id, datetime.now().isoformat(),
            ),
        )
        is_new = cursor.rowcount > 0
        existing = self.find_reservation(program.station_id, program.start)
        if existing is None:
            raise RuntimeError("予約の保存に失敗しました")
        if not is_new and source == SOURCE_MANUAL and existing.status == STATUS_CANCELLED:
            self.update_status(existing.id, STATUS_SCHEDULED)
            return self.get_reservation(existing.id) or existing, True
        return existing, is_new

    def find_reservation(self, station_id: str, start: datetime) -> Reservation | None:
        rows = self._query(
            f"SELECT {_RES_COLUMNS} FROM reservations WHERE station_id = ? AND start = ?",
            (station_id, start.isoformat()),
        )
        return _row_to_reservation(rows[0]) if rows else None

    def get_reservation(self, reservation_id: int) -> Reservation | None:
        rows = self._query(
            f"SELECT {_RES_COLUMNS} FROM reservations WHERE id = ?", (reservation_id,)
        )
        return _row_to_reservation(rows[0]) if rows else None

    def list_reservations(
        self,
        statuses: Iterable[str] = (STATUS_SCHEDULED, STATUS_RECORDING),
        start_from: datetime | None = None,
        start_to: datetime | None = None,
    ) -> tuple[Reservation, ...]:
        status_list = tuple(statuses)
        placeholders = ",".join("?" for _ in status_list)
        sql = f"SELECT {_RES_COLUMNS} FROM reservations WHERE status IN ({placeholders})"
        params: list[object] = list(status_list)
        if start_from is not None:
            sql += " AND start >= ?"
            params.append(start_from.isoformat())
        if start_to is not None:
            sql += " AND start < ?"
            params.append(start_to.isoformat())
        rows = self._query(sql + " ORDER BY start", params)
        return tuple(_row_to_reservation(r) for r in rows)

    def due_reservations(self, now: datetime, lead: timedelta) -> tuple[Reservation, ...]:
        """開始時刻 - lead を過ぎ、まだ終了していない予約."""
        threshold = now + lead
        return tuple(
            r for r in self.list_reservations((STATUS_SCHEDULED,))
            if r.start <= threshold and r.end > now
        )

    def update_status(
        self, reservation_id: int, status: str, file_path: str | None = None, error: str = ""
    ) -> None:
        if file_path is None:
            self._execute(
                "UPDATE reservations SET status = ?, error = ? WHERE id = ?",
                (status, error, reservation_id),
            )
        else:
            self._execute(
                "UPDATE reservations SET status = ?, error = ?, file_path = ? WHERE id = ?",
                (status, error, file_path, reservation_id),
            )

    def cancel(self, reservation_id: int) -> bool:
        cursor = self._execute(
            "UPDATE reservations SET status = ? WHERE id = ? AND status = ?",
            (STATUS_CANCELLED, reservation_id, STATUS_SCHEDULED),
        )
        return cursor.rowcount > 0

    def recover_interrupted(self, now: datetime) -> tuple[Reservation, ...]:
        """再起動で中断した処理を復旧する.

        録音中だった予約は放送中なら再予約・終了済みなら失敗にする。
        タグ付け/アップロード中だった予約はエラーを付けて再送対象にする。
        """
        stuck = self.list_reservations((STATUS_RECORDING,))
        for r in stuck:
            if r.end > now:
                self.update_status(r.id, STATUS_SCHEDULED)
            else:
                self.update_status(r.id, STATUS_FAILED, error="録音中にプロセスが停止しました")
        uploading = tuple(r for r in self.list_reservations((STATUS_RECORDED,)) if not r.error)
        for r in uploading:
            self.update_status(
                r.id, STATUS_RECORDED, file_path=r.file_path, error="再起動で中断したため再送します"
            )
        return stuck + uploading

    def busy_reservations(self, now: datetime, lead: timedelta) -> tuple[Reservation, ...]:
        """録音中・アップロード中、または lead 以内に録音が始まる予約."""
        active = self.list_reservations((STATUS_RECORDING,))
        uploading = tuple(r for r in self.list_reservations((STATUS_RECORDED,)) if not r.error)
        return active + uploading + self.due_reservations(now, lead)

    # ---- meta ----
    def get_meta(self, key: str) -> str | None:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0]["value"] if rows else None

    def set_meta(self, key: str, value: str) -> None:
        self._execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
