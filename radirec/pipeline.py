"""1 件の予約について 録音 → タグ付け → アップロード → 通知 を行う."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import requests

from radirec.config import Config
from radirec.models import STATUS_DONE, STATUS_FAILED, STATUS_RECORDED, Reservation
from radirec.notifier import Notifier
from radirec.recorder import Recorder, RecordError
from radirec.store import Store
from radirec.tagger import tag_file
from radirec import uploader

logger = logging.getLogger(__name__)

_UNSAFE_CHARS = re.compile(r'[\\/:*?"<>|\s]+')
MAX_TITLE_LEN = 60


def output_filename(res: Reservation) -> str:
    title = _UNSAFE_CHARS.sub("_", res.title).strip("_")[:MAX_TITLE_LEN] or "program"
    return f"{res.station_id}_{res.start:%Y-%m-%d_%H-%M}_{title}.m4a"


@dataclass(frozen=True)
class PipelineResult:
    ok: bool
    message: str


class Pipeline:
    def __init__(
        self,
        config: Config,
        store: Store,
        recorder: Recorder,
        notifier: Notifier,
        session: requests.Session | None = None,
    ) -> None:
        self._config = config
        self._store = store
        self._recorder = recorder
        self._notifier = notifier
        self._session = session or requests.Session()

    def with_config(self, config: Config) -> "Pipeline":
        return Pipeline(config, self._store, self._recorder, self._notifier, self._session)

    def run(self, res: Reservation) -> PipelineResult:
        output = self._config.recording.work_dir / output_filename(res)
        end_at = res.end + timedelta(seconds=self._config.recording.margin_after_sec)
        try:
            path = self._recorder.record(res.station_id, end_at, output)
        except RecordError as exc:
            self._store.update_status(res.id, STATUS_FAILED, error=str(exc))
            self._notifier.post(f":x: 録音失敗 [{res.id}] {_label(res)}\n{exc}")
            return PipelineResult(False, str(exc))
        except Exception as exc:  # 想定外でもステータスは確実に更新する
            logger.exception("録音処理で予期しないエラー: %s", res)
            self._store.update_status(res.id, STATUS_FAILED, error=repr(exc))
            self._notifier.post(f":x: 録音失敗 [{res.id}] {_label(res)}\n{exc!r}")
            return PipelineResult(False, repr(exc))

        self._store.update_status(res.id, STATUS_RECORDED, file_path=str(path))
        self._tag(path, res)
        return self.upload(self._store.get_reservation(res.id) or res, path)

    def _tag(self, path: Path, res: Reservation) -> None:
        try:
            tag_file(path, res, self._session)
        except Exception as exc:  # タグ失敗でも音声は残す
            logger.exception("タグ書き込みに失敗: %s", path)
            self._notifier.post(f":warning: タグ書き込み失敗 {path.name}: {exc!r}")

    def upload(self, res: Reservation, path: Path) -> PipelineResult:
        size_mb = path.stat().st_size / 1_000_000 if path.exists() else 0
        if not self._config.upload.enabled:
            self._store.update_status(res.id, STATUS_DONE, file_path=str(path))
            self._notifier.post(f":white_check_mark: 録音完了 {_label(res)} ({size_mb:.1f}MB)\n{path}")
            return PipelineResult(True, str(path))
        try:
            dest = uploader.upload(self._config.upload, path)
        except uploader.UploadError as exc:
            self._store.update_status(res.id, STATUS_RECORDED, file_path=str(path), error=str(exc))
            self._notifier.post(
                f":warning: アップロード失敗（後で再試行します）{_label(res)}\n{exc}"
            )
            return PipelineResult(False, str(exc))
        self._store.update_status(res.id, STATUS_DONE, file_path=dest)
        self._notifier.post(f":white_check_mark: 録音完了 {_label(res)} ({size_mb:.1f}MB)\n{dest}")
        return PipelineResult(True, dest)

    def retry_uploads(self) -> None:
        if not self._config.upload.enabled:
            return
        for res in self._store.list_reservations((STATUS_RECORDED,)):
            if not res.error:
                continue  # エラーなし = 現在タグ付け/アップロード処理中
            path = Path(res.file_path)
            if not path.exists():
                self._store.update_status(res.id, STATUS_FAILED, error=f"ファイルがありません: {path}")
                continue
            self.upload(res, path)


def _label(res: Reservation) -> str:
    return f"{res.station_name or res.station_id}「{res.title}」{res.start:%m/%d %H:%M}"
