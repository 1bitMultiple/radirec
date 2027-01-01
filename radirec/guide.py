"""radiko 番組表 v3 API の取得とパース（NHK R1/FM も JOAK/JOAK-FM として含まれる）."""

from __future__ import annotations

import html
import logging
import re
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable

import requests

from radirec.models import BROADCAST_DAY_START_HOUR, JST, Program

logger = logging.getLogger(__name__)

RADIKO_DATE_URL = "https://radiko.jp/v3/program/date/{day}/{area}.xml"
HTTP_TIMEOUT_SEC = 30
CACHE_TTL = timedelta(minutes=30)

_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_SPACE_RE = re.compile(r"[ \t　]+")
_NEWLINES_RE = re.compile(r"\n{3,}")


class GuideError(Exception):
    """番組表の取得・解析に失敗."""


def clean_text(raw: str | None) -> str:
    """HTML タグやエンティティを除いたプレーンテキストにする."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = _BR_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    lines = (_SPACE_RE.sub(" ", line).strip() for line in text.splitlines())
    return _NEWLINES_RE.sub("\n\n", "\n".join(lines)).strip()


def parse_radiko_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=JST)


def broadcast_day(moment: datetime) -> date:
    """radiko の番組表上の日付（5:00 区切り）."""
    return (moment.astimezone(JST) - timedelta(hours=BROADCAST_DAY_START_HOUR)).date()


def _text(elem: ET.Element, path: str) -> str:
    found = elem.find(path)
    return found.text or "" if found is not None else ""


def _parse_prog(station_id: str, station_name: str, prog: ET.Element) -> Program:
    tags = tuple(
        name.text.strip()
        for name in prog.findall("./tag/item/name")
        if name.text and name.text.strip()
    )
    desc = clean_text(_text(prog, "desc"))
    info = clean_text(_text(prog, "info"))
    return Program(
        station_id=station_id,
        station_name=station_name,
        prog_id=prog.get("id", ""),
        start=parse_radiko_time(prog.get("ft", "")),
        end=parse_radiko_time(prog.get("to", "")),
        title=clean_text(_text(prog, "title")) or "-",
        performer=clean_text(_text(prog, "pfm")),
        description="\n\n".join(t for t in (desc, info) if t),
        image_url=_text(prog, "img").strip(),
        tags=tags,
    )


def parse_guide_xml(xml_text: str | bytes) -> tuple[Program, ...]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise GuideError(f"番組表XMLの解析に失敗: {exc}") from exc
    programs: list[Program] = []
    for station in root.iter("station"):
        station_id = station.get("id", "")
        station_name = _text(station, "name")
        for prog in station.iter("prog"):
            try:
                programs.append(_parse_prog(station_id, station_name, prog))
            except ValueError as exc:
                logger.warning("番組をスキップ（時刻が不正）: %s %s", station_id, exc)
    return tuple(programs)


@dataclass(frozen=True)
class _CacheEntry:
    fetched_at: datetime
    programs: tuple[Program, ...]


class GuideClient:
    """番組表をエリア・日付単位で取得してキャッシュする（スレッドセーフ）.

    area を省略したメソッドは、既定エリア（設定ファイルの radiko.area）を使う。
    """

    def __init__(self, area: str, session: requests.Session | None = None) -> None:
        self._area = area
        self._session = session or requests.Session()
        self._cache: dict[tuple[str, date], _CacheEntry] = {}
        self._lock = threading.Lock()

    @property
    def area(self) -> str:
        return self._area

    def fetch_day(
        self, day: date, now: datetime | None = None, area: str | None = None
    ) -> tuple[Program, ...]:
        now = now or datetime.now(JST)
        key = (area or self._area, day)
        with self._lock:
            entry = self._cache.get(key)
        if entry and now - entry.fetched_at < CACHE_TTL:
            return entry.programs
        programs = self._download(*key)
        with self._lock:
            self._cache = {**self._cache, key: _CacheEntry(now, programs)}
        return programs

    def _download(self, area: str, day: date) -> tuple[Program, ...]:
        url = RADIKO_DATE_URL.format(day=day.strftime("%Y%m%d"), area=area)
        try:
            res = self._session.get(url, timeout=HTTP_TIMEOUT_SEC)
            res.raise_for_status()
        except requests.RequestException as exc:
            raise GuideError(f"番組表の取得に失敗 ({url}): {exc}") from exc
        return parse_guide_xml(res.content)

    def fetch_days(self, first: date, days: int, area: str | None = None) -> tuple[Program, ...]:
        result: list[Program] = []
        for offset in range(days):
            day = first + timedelta(days=offset)
            try:
                result.extend(self.fetch_day(day, area=area))
            except GuideError as exc:
                # 先の日付は未公開のことがあるので警告のみ
                logger.warning("%s の番組表を取得できません: %s", day, exc)
        return tuple(result)

    def programs_on(self, day: date) -> tuple[Program, ...]:
        """カレンダー日付 day の 0:00〜24:00 に始まる番組（既定エリア）."""
        candidates = self.fetch_days(day - timedelta(days=1), 2)
        return tuple(sorted(
            (p for p in candidates if p.start.date() == day),
            key=lambda p: (p.station_id, p.start),
        ))

    def find_at(
        self, station_id: str, moment: datetime, area: str | None = None
    ) -> Program | None:
        """指定局で moment に放送中の番組."""
        for program in self.fetch_day(broadcast_day(moment), area=area):
            if program.station_id == station_id and program.start <= moment < program.end:
                return program
        return None

    def stations(self, day: date, area: str | None = None) -> tuple[tuple[str, str], ...]:
        return unique_stations(self.fetch_day(day, area=area))


def unique_stations(programs: Iterable[Program]) -> tuple[tuple[str, str], ...]:
    seen: dict[str, str] = {}
    for p in programs:
        seen.setdefault(p.station_id, p.station_name)
    return tuple(seen.items())
