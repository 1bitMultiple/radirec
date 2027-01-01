"""Slack / CLI 共通の操作（番組表・検索・予約・キーワード）."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Callable

from radirec.areas import area_name, resolve_area
from radirec.guide import GuideClient, broadcast_day
from radirec.matching import find_matches, search
from radirec.models import (
    JST,
    SOURCE_KEYWORD,
    SOURCE_MANUAL,
    STATUS_RECORDING,
    STATUS_SCHEDULED,
    Keyword,
    Program,
    Reservation,
)
from radirec.store import Store

logger = logging.getLogger(__name__)

_RELATIVE_DAYS = {"今日": 0, "きょう": 0, "today": 0, "明日": 1, "あした": 1,
                  "tomorrow": 1, "明後日": 2, "あさって": 2}


class ServiceError(Exception):
    """利用者向けのエラー（メッセージをそのまま表示する）."""


def parse_day(text: str, today: date) -> date:
    """今日/明日/あさって/+N/YYYYMMDD/MMDD/M/D を日付にする."""
    value = text.strip().lower()
    if value in _RELATIVE_DAYS:
        return today + timedelta(days=_RELATIVE_DAYS[value])
    if re.fullmatch(r"\+\d{1,2}", value):
        return today + timedelta(days=int(value[1:]))
    try:
        if re.fullmatch(r"\d{8}", value):
            return datetime.strptime(value, "%Y%m%d").date()
        match = re.fullmatch(r"(\d{1,2})[/-]?(\d{2})", value) or re.fullmatch(
            r"(\d{1,2})/(\d{1,2})", value
        )
        if match:
            candidate = date(today.year, int(match[1]), int(match[2]))
            # 過去の月日なら翌年とみなす（年末に1月の番組を指定する場合）
            return candidate if candidate >= today - timedelta(days=7) else candidate.replace(
                year=today.year + 1
            )
    except ValueError as exc:
        raise ServiceError(f"日付が不正です: {text}") from exc
    raise ServiceError(f"日付の形式がわかりません: {text}（例: 明日, 1230, 12/30, 20261230）")


def parse_hhmm(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{1,2}):?(\d{2})", text.strip())
    if not match or int(match[1]) > 29 or int(match[2]) > 59:
        raise ServiceError(f"時刻は HHMM か HH:MM で指定してください: {text}")
    return int(match[1]), int(match[2])


class RadirecService:
    def __init__(
        self,
        store: Store,
        guide: GuideClient,
        guide_days: int = 7,
        now_fn: Callable[[], datetime] = lambda: datetime.now(JST),
        areafree: bool = False,
    ) -> None:
        self.store = store
        self.guide = guide
        self._guide_days = guide_days
        self._now = now_fn
        self._areafree = areafree

    def now(self) -> datetime:
        return self._now()

    def today(self) -> date:
        return self._now().date()

    def resolve_area(self, text: str) -> str:
        """エリア指定を JP 形式にする。空なら既定エリア。他エリアはプレミアム設定が必要."""
        if not text.strip():
            return self.guide.area
        try:
            area = resolve_area(text)
        except ValueError as exc:
            raise ServiceError(str(exc)) from exc
        if area != self.guide.area and not self._areafree:
            raise ServiceError(
                f"他のエリア（{area_name(area)} {area}）を使うには radiko プレミアム会員の設定"
                "（config.toml の [radiko] mail / password）が必要です"
            )
        return area

    def _upcoming_programs(self, area: str | None = None) -> tuple[Program, ...]:
        first = broadcast_day(self._now())
        return self.guide.fetch_days(first, self._guide_days, area=area)

    def _station_id(self, text: str, area: str | None = None) -> str:
        wanted = text.strip()
        stations = self.guide.stations(broadcast_day(self._now()), area=area)
        for sid, name in stations:
            if wanted.upper() == sid.upper() or wanted == name:
                return sid
        for sid, name in stations:
            if wanted and wanted in name:
                return sid
        ids = ", ".join(sid for sid, _ in stations)
        raise ServiceError(f"放送局が見つかりません: {text}（局ID: {ids}）")

    def stations(self, area_text: str = "") -> tuple[tuple[str, str], ...]:
        area = self.resolve_area(area_text)
        return self.guide.stations(broadcast_day(self._now()), area=area)

    def guide_for(
        self, station: str, day_text: str = "今日", area_text: str = ""
    ) -> tuple[Program, ...]:
        area = self.resolve_area(area_text)
        station_id = self._station_id(station, area)
        day = parse_day(day_text, self.today())
        return tuple(p for p in self.guide.fetch_day(day, area=area) if p.station_id == station_id)

    def search(self, word: str, station: str = "", area_text: str = "") -> tuple[Program, ...]:
        if not word.strip():
            raise ServiceError("検索語を指定してください")
        area = self.resolve_area(area_text)
        station_id = self._station_id(station, area) if station else ""
        return search(self._upcoming_programs(area), word, self._now(), station_id)

    def reserve_program(self, program: Program) -> tuple[Reservation, bool]:
        if program.end <= self._now():
            raise ServiceError(f"放送が終了しています: {program.title}")
        return self.store.add_reservation(program, SOURCE_MANUAL)

    def reserve_by_start(
        self, station_id: str, start_iso: str, area_text: str = ""
    ) -> tuple[Reservation, bool]:
        area = self.resolve_area(area_text)
        start = datetime.fromisoformat(start_iso)
        program = next(
            (p for p in self.guide.fetch_day(broadcast_day(start), area=area)
             if p.station_id == station_id and p.start == start),
            None,
        )
        if program is None:
            raise ServiceError("番組表に該当番組が見つかりません（番組表が更新された可能性があります）")
        return self.reserve_program(program)

    def reserve_at(
        self, station: str, day_text: str, hhmm: str, area_text: str = ""
    ) -> tuple[Reservation, bool]:
        area = self.resolve_area(area_text)
        station_id = self._station_id(station, area)
        day = parse_day(day_text, self.today())
        hour, minute = parse_hhmm(hhmm)
        # 25:30 のような深夜表記にも対応
        moment = datetime(day.year, day.month, day.day, tzinfo=JST) + timedelta(
            hours=hour, minutes=minute
        )
        program = self.guide.find_at(station_id, moment, area=area)
        if program is None:
            raise ServiceError(f"{station_id} の {moment:%m/%d %H:%M} に番組が見つかりません")
        return self.reserve_program(program)

    def cancel(self, reservation_id: int) -> Reservation:
        res = self.store.get_reservation(reservation_id)
        if res is None:
            raise ServiceError(f"予約 [{reservation_id}] はありません")
        if not self.store.cancel(reservation_id):
            raise ServiceError(f"予約 [{reservation_id}] は取り消せません（状態: {res.status}）")
        return res

    def upcoming(self) -> tuple[Reservation, ...]:
        return self.store.list_reservations((STATUS_SCHEDULED, STATUS_RECORDING))

    def reservations_on(self, day: date) -> tuple[Reservation, ...]:
        start = datetime(day.year, day.month, day.day, tzinfo=JST)
        return self.store.list_reservations(
            (STATUS_SCHEDULED, STATUS_RECORDING), start, start + timedelta(days=1)
        )

    def add_keyword(self, word: str, station: str = "") -> Keyword:
        station_id = self._station_id(station) if station else ""
        try:
            return self.store.add_keyword(word, station_id)
        except ValueError as exc:
            raise ServiceError(str(exc)) from exc

    def remove_keyword(self, keyword_id: int) -> None:
        if not self.store.remove_keyword(keyword_id):
            raise ServiceError(f"キーワード [{keyword_id}] はありません")

    def keywords(self) -> tuple[Keyword, ...]:
        return self.store.list_keywords()

    def apply_keywords(self) -> tuple[Reservation, ...]:
        """番組表とキーワードを照合して自動予約し、新規予約を返す."""
        keywords = self.store.list_keywords()
        if not keywords:
            return ()
        created: list[Reservation] = []
        for program, keyword in find_matches(self._upcoming_programs(), keywords, self._now()):
            res, is_new = self.store.add_reservation(program, SOURCE_KEYWORD, keyword.id)
            if is_new:
                logger.info("自動予約: %s (キーワード: %s)", res.title, keyword.word)
                created.append(res)
        return tuple(created)
