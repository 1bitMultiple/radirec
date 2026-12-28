import shutil
import subprocess
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from mutagen.mp4 import MP4, MP4Cover

from radirec import uploader
from radirec.config import UploadConfig
from radirec.models import (
    JST,
    SOURCE_MANUAL,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_RECORDED,
    Program,
    Reservation,
)
from radirec.pipeline import Pipeline, output_filename
from radirec.recorder import RecordError
from radirec.store import Store
from radirec.tagger import build_tags, detect_image_format, fetch_image, write_tags

from conftest import FakeResponse, FakeSession, RecordingNotifier, completed

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16

PROGRAM = Program(
    station_id="TBS", station_name="TBSラジオ", prog_id="1",
    start=datetime(2026, 12, 28, 9, 0, tzinfo=JST), end=datetime(2026, 12, 28, 9, 30, tzinfo=JST),
    title='深夜の馬鹿力: "特番"/2', performer="伊集院光", description="説明",
    image_url="https://img.example/a.png",
)


def reservation(**overrides) -> Reservation:
    base = Reservation(
        id=1, station_id=PROGRAM.station_id, station_name=PROGRAM.station_name,
        start=PROGRAM.start, end=PROGRAM.end, title=PROGRAM.title, performer=PROGRAM.performer,
        description=PROGRAM.description, image_url=PROGRAM.image_url,
        source=SOURCE_MANUAL, status="recording",
    )
    return replace(base, **overrides)


def test_detect_image_format():
    assert detect_image_format(PNG) == MP4Cover.FORMAT_PNG
    assert detect_image_format(JPEG) == MP4Cover.FORMAT_JPEG
    assert detect_image_format(b"GIF89a") is None


def test_build_tags_follows_previous_convention():
    tags = build_tags(reservation())

    assert tags["\xa9alb"] == [PROGRAM.title]
    assert tags["\xa9nam"] == ["2026年12月28日"]
    assert tags["\xa9day"] == ["2026-12-28"]
    assert tags["aART"] == ["伊集院光"] and tags["pcst"] == [True]
    assert "\xa9ART" not in build_tags(reservation(performer=""))


def test_fetch_image_falls_back_to_next_url():
    session = FakeSession({"a.png": FakeResponse(content=b"<html>"), "logo": FakeResponse(content=PNG)})

    assert fetch_image(("", "https://img.example/a.png", "https://x/logo"), session) == PNG  # type: ignore[arg-type]
    assert fetch_image(("https://missing",), session) is None  # type: ignore[arg-type]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が必要")
def test_write_tags_to_real_m4a(tmp_path: Path):
    path = tmp_path / "t.m4a"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
         "-t", "1", "-c:a", "aac", "-y", str(path)],
        check=True,
    )

    write_tags(path, reservation(), PNG)

    tags = MP4(str(path)).tags
    assert tags["\xa9alb"] == [PROGRAM.title]
    assert tags["covr"][0].imageformat == MP4Cover.FORMAT_PNG


def test_output_filename_is_safe():
    name = output_filename(reservation())
    assert name.startswith("TBS_2026-12-28_09-00_") and name.endswith(".m4a")
    assert "/" not in name and '"' not in name and ":" not in name.replace(".m4a", "")


def test_upload_builds_rclone_moveto(tmp_path: Path):
    calls = []
    src = tmp_path / "a.m4a"

    dest = uploader.upload(UploadConfig(remote="gdrive:/r/"), src, runner=lambda c, **k: calls.append(c) or completed())

    assert dest == "gdrive:/r/a.m4a"
    assert calls[0][:4] == ["rclone", "moveto", str(src), "gdrive:/r/a.m4a"]
    with pytest.raises(uploader.UploadError):
        uploader.upload(UploadConfig(), src, runner=lambda c, **k: completed(1, "denied"))


class FakeRecorder:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def record(self, station_id: str, end_at: datetime, output: Path) -> Path:
        if self.error:
            raise self.error
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"x" * 1000)
        return output


def make_pipeline(config, store, recorder, monkeypatch, upload_ok=True):
    notifier = RecordingNotifier()
    monkeypatch.setattr("radirec.pipeline.tag_file", lambda *a: None)

    def fake_upload(cfg, path):
        if not upload_ok:
            raise uploader.UploadError("network")
        return f"{cfg.remote}/{path.name}"

    monkeypatch.setattr("radirec.pipeline.uploader.upload", fake_upload)
    return Pipeline(config, store, recorder, notifier, FakeSession()), notifier  # type: ignore[arg-type]


def test_pipeline_success_marks_done(config, store: Store, monkeypatch):
    res, _ = store.add_reservation(PROGRAM, SOURCE_MANUAL)
    pipeline, notifier = make_pipeline(config, store, FakeRecorder(), monkeypatch)

    result = pipeline.run(res)

    saved = store.get_reservation(res.id)
    assert result.ok and saved.status == STATUS_DONE
    assert saved.file_path.startswith("gdrive:/radiko/test/TBS_")
    assert "録音完了" in notifier.messages[-1]


def test_pipeline_record_failure_marks_failed(config, store: Store, monkeypatch):
    res, _ = store.add_reservation(PROGRAM, SOURCE_MANUAL)
    pipeline, notifier = make_pipeline(config, store, FakeRecorder(RecordError("boom")), monkeypatch)

    assert not pipeline.run(res).ok
    assert store.get_reservation(res.id).status == STATUS_FAILED
    assert "録音失敗" in notifier.messages[-1]


def test_pipeline_unexpected_error_still_marks_failed(config, store: Store, monkeypatch):
    res, _ = store.add_reservation(PROGRAM, SOURCE_MANUAL)
    pipeline, _ = make_pipeline(config, store, FakeRecorder(OSError("disk full")), monkeypatch)

    assert not pipeline.run(res).ok
    assert "disk full" in store.get_reservation(res.id).error


def test_upload_failure_is_retried_later(config, store: Store, monkeypatch):
    res, _ = store.add_reservation(PROGRAM, SOURCE_MANUAL)
    pipeline, _ = make_pipeline(config, store, FakeRecorder(), monkeypatch, upload_ok=False)

    assert not pipeline.run(res).ok
    assert store.get_reservation(res.id).status == STATUS_RECORDED

    retry, _ = make_pipeline(config, store, FakeRecorder(), monkeypatch, upload_ok=True)
    retry.retry_uploads()
    assert store.get_reservation(res.id).status == STATUS_DONE


def test_upload_disabled_keeps_local_file(config, store: Store, monkeypatch):
    res, _ = store.add_reservation(PROGRAM, SOURCE_MANUAL)
    local = replace(config, upload=replace(config.upload, enabled=False))
    pipeline, _ = make_pipeline(local, store, FakeRecorder(), monkeypatch)

    assert pipeline.run(res).ok
    saved = store.get_reservation(res.id)
    assert saved.status == STATUS_DONE and Path(saved.file_path).exists()
