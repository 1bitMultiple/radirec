"""常駐ループ: 番組表更新・自動予約・録音起動・毎日の通知."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timedelta
from typing import Callable

from radirec.config import Config
from radirec.formatting import plain_lines, reservation_line
from radirec.guide import GuideError
from radirec.models import STATUS_RECORDING, Reservation
from radirec.notifier import Notifier
from radirec.pipeline import Pipeline
from radirec.service import RadirecService

logger = logging.getLogger(__name__)

TICK_SEC = 15
META_LAST_NOTIFY = "last_daily_notify"


def should_notify(now: datetime, notify_at: time, last_notified: str | None) -> bool:
    """当日の通知時刻を過ぎていて、まだ当日分を送っていなければ True."""
    if now.time() < notify_at:
        return False
    return last_notified != now.date().isoformat()


def tomorrow_message(service: RadirecService) -> str:
    tomorrow = service.today() + timedelta(days=1)
    lines = (reservation_line(r) for r in service.reservations_on(tomorrow))
    body = plain_lines(lines, "録音予定はありません")
    return f":radio: *明日 {tomorrow:%m/%d} の録音予定*\n{body}"


class Scheduler:
    def __init__(
        self,
        config: Config,
        service: RadirecService,
        pipeline: Pipeline,
        notifier: Notifier,
        spawn: Callable[[Callable[[], object]], None] | None = None,
    ) -> None:
        self._config = config
        self._service = service
        self._pipeline = pipeline
        self._notifier = notifier
        self._spawn = spawn or _spawn_thread
        self._last_refresh: datetime | None = None

    def recover(self) -> None:
        stuck = self._service.store.recover_interrupted(self._service.now())
        if stuck:
            logger.warning("中断していた録音 %d 件を復旧しました", len(stuck))

    def refresh_if_needed(self, now: datetime, force: bool = False) -> None:
        interval = timedelta(minutes=self._config.guide_refresh_min)
        if not force and self._last_refresh and now - self._last_refresh < interval:
            return
        self._last_refresh = now
        try:
            created = self._service.apply_keywords()
        except GuideError as exc:
            logger.error("番組表の更新に失敗: %s", exc)
            return
        if created:
            lines = "\n".join(reservation_line(r) for r in created)
            self._notifier.post(f":sparkles: キーワードで {len(created)} 件を自動予約しました\n{lines}")
        self._pipeline.retry_uploads()

    def start_due(self, now: datetime) -> tuple[Reservation, ...]:
        lead = timedelta(seconds=self._config.recording.margin_before_sec)
        due = self._service.store.due_reservations(now, lead)
        for res in due:
            self._service.store.update_status(res.id, STATUS_RECORDING)
            logger.info("録音を起動: [%d] %s %s", res.id, res.station_id, res.title)
            self._spawn(lambda r=res: self._pipeline.run(r))
        return due

    def notify_if_needed(self, now: datetime) -> None:
        store = self._service.store
        if not should_notify(now, self._config.slack.notify_time, store.get_meta(META_LAST_NOTIFY)):
            return
        store.set_meta(META_LAST_NOTIFY, now.date().isoformat())
        self.refresh_if_needed(now, force=True)
        self._notifier.post(tomorrow_message(self._service))

    def tick(self) -> None:
        now = self._service.now()
        self.refresh_if_needed(now)
        self.start_due(now)
        self.notify_if_needed(now)

    def run_forever(self, stop: threading.Event) -> None:
        self.recover()
        logger.info("スケジューラ開始")
        while not stop.is_set():
            try:
                self.tick()
            except Exception:  # ループを止めない
                logger.exception("スケジューラでエラー")
            stop.wait(TICK_SEC)
        logger.info("スケジューラ停止")


def _spawn_thread(target: Callable[[], object]) -> None:
    threading.Thread(target=target, daemon=False).start()
