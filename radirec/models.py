"""ドメインモデル（すべてイミュータブル）."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9), "JST")

# radiko の番組表は 5:00 で日付が切り替わる
BROADCAST_DAY_START_HOUR = 5

STATUS_SCHEDULED = "scheduled"
STATUS_RECORDING = "recording"
STATUS_RECORDED = "recorded"  # 録音済み・未アップロード
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

SOURCE_KEYWORD = "keyword"
SOURCE_MANUAL = "manual"


@dataclass(frozen=True)
class Program:
    station_id: str
    station_name: str
    prog_id: str
    start: datetime
    end: datetime
    title: str
    performer: str
    description: str
    image_url: str
    tags: tuple[str, ...] = ()

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


@dataclass(frozen=True)
class Keyword:
    id: int
    word: str
    station_id: str  # "" は全局対象


@dataclass(frozen=True)
class Reservation:
    id: int
    station_id: str
    station_name: str
    start: datetime
    end: datetime
    title: str
    performer: str
    description: str
    image_url: str
    source: str
    status: str
    keyword_id: int | None = None
    file_path: str = ""
    error: str = ""

    @property
    def duration(self) -> timedelta:
        return self.end - self.start
