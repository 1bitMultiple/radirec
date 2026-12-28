"""設定ファイル (TOML) の読み込みと検証."""

from __future__ import annotations

import logging
import os
import stat
import tomllib
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATHS = (
    Path("~/.config/radirec/config.toml"),
    Path("./config.toml"),
)
CONFIG_ENV = "RADIREC_CONFIG"


class ConfigError(Exception):
    """設定ファイルが不正."""


@dataclass(frozen=True)
class RadikoConfig:
    area: str = "JP13"
    mail: str = ""
    password: str = ""

    @property
    def has_premium(self) -> bool:
        return bool(self.mail and self.password)


@dataclass(frozen=True)
class NhkConfig:
    use_radiru: bool = True  # NHK(JOAK/JOAK-FM)はらじる★らじるから録音
    area: str = "tokyo"  # config_web.xml の <area>


@dataclass(frozen=True)
class RecordingConfig:
    work_dir: Path = Path("~/radirec/work")
    margin_before_sec: int = 60
    margin_after_sec: int = 60
    ffmpeg: str = "ffmpeg"
    max_retries: int = 5


@dataclass(frozen=True)
class UploadConfig:
    enabled: bool = True
    rclone: str = "rclone"
    remote: str = "gdrive:/radiko"


@dataclass(frozen=True)
class SlackConfig:
    bot_token: str = ""
    app_token: str = ""
    channel: str = ""
    notify_time: time = time(20, 0)

    @property
    def can_post(self) -> bool:
        return bool(self.bot_token and self.channel)

    @property
    def can_listen(self) -> bool:
        return bool(self.bot_token and self.app_token)


@dataclass(frozen=True)
class Config:
    radiko: RadikoConfig
    nhk: NhkConfig
    recording: RecordingConfig
    upload: UploadConfig
    slack: SlackConfig
    db_path: Path
    guide_refresh_min: int
    guide_days: int


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] はテーブルで指定してください")
    return value


def _typed(section: dict[str, Any], key: str, expected: type, default: Any) -> Any:
    value = section.get(key, default)
    if expected is int and isinstance(value, bool):
        raise ConfigError(f"{key} は整数で指定してください: {value!r}")
    if not isinstance(value, expected):
        raise ConfigError(f"{key} の型が不正です（{expected.__name__} が必要）: {value!r}")
    return value


def _parse_time(value: str) -> time:
    try:
        hour, minute = (int(v) for v in value.split(":"))
        return time(hour, minute)
    except ValueError as exc:
        raise ConfigError(f"notify_time は HH:MM 形式で指定してください: {value!r}") from exc


def _path(value: str) -> Path:
    return Path(value).expanduser()


def parse_config(raw: dict[str, Any]) -> Config:
    radiko = _section(raw, "radiko")
    nhk = _section(raw, "nhk")
    rec = _section(raw, "recording")
    up = _section(raw, "upload")
    slack = _section(raw, "slack")
    storage = _section(raw, "storage")
    guide = _section(raw, "guide")

    config = Config(
        radiko=RadikoConfig(
            area=_typed(radiko, "area", str, "JP13"),
            mail=_typed(radiko, "mail", str, ""),
            password=_typed(radiko, "password", str, ""),
        ),
        nhk=NhkConfig(
            use_radiru=_typed(nhk, "use_radiru", bool, True),
            area=_typed(nhk, "area", str, "tokyo"),
        ),
        recording=RecordingConfig(
            work_dir=_path(_typed(rec, "work_dir", str, "~/radirec/work")),
            margin_before_sec=_typed(rec, "margin_before_sec", int, 60),
            margin_after_sec=_typed(rec, "margin_after_sec", int, 60),
            ffmpeg=_typed(rec, "ffmpeg", str, "ffmpeg"),
            max_retries=_typed(rec, "max_retries", int, 5),
        ),
        upload=UploadConfig(
            enabled=_typed(up, "enabled", bool, True),
            rclone=_typed(up, "rclone", str, "rclone"),
            remote=_typed(up, "remote", str, "gdrive:/radiko").rstrip("/"),
        ),
        slack=SlackConfig(
            bot_token=_typed(slack, "bot_token", str, ""),
            app_token=_typed(slack, "app_token", str, ""),
            channel=_typed(slack, "channel", str, ""),
            notify_time=_parse_time(_typed(slack, "notify_time", str, "20:00")),
        ),
        db_path=_path(_typed(storage, "db_path", str, "~/radirec/radirec.db")),
        guide_refresh_min=_typed(guide, "refresh_interval_min", int, 60),
        guide_days=_typed(guide, "days", int, 7),
    )
    _validate(config)
    return config


def _validate(config: Config) -> None:
    if bool(config.radiko.mail) != bool(config.radiko.password):
        raise ConfigError("radiko の mail と password は両方指定するか、両方空にしてください")
    if config.recording.margin_before_sec < 0 or config.recording.margin_after_sec < 0:
        raise ConfigError("margin_*_sec は 0 以上で指定してください")
    if config.guide_refresh_min < 5:
        raise ConfigError("refresh_interval_min は 5 以上で指定してください")
    if not 1 <= config.guide_days <= 7:
        raise ConfigError("guide.days は 1〜7 で指定してください")
    if config.slack.app_token and not config.slack.app_token.startswith("xapp-"):
        raise ConfigError("slack.app_token は xapp- で始まるトークンを指定してください")
    if config.slack.bot_token and not config.slack.bot_token.startswith("xoxb-"):
        raise ConfigError("slack.bot_token は xoxb- で始まるトークンを指定してください")


def resolve_config_path(explicit: str | None) -> Path:
    candidates = [Path(explicit)] if explicit else []
    env = os.environ.get(CONFIG_ENV)
    if env:
        candidates.append(Path(env))
    candidates.extend(DEFAULT_CONFIG_PATHS)
    for candidate in candidates:
        path = candidate.expanduser()
        if path.is_file():
            return path
    searched = ", ".join(str(c) for c in candidates)
    raise ConfigError(f"設定ファイルが見つかりません（探した場所: {searched}）")


def _warn_if_world_readable(path: Path) -> None:
    mode = path.stat().st_mode
    if mode & (stat.S_IRGRP | stat.S_IROTH):
        logger.warning("%s が他ユーザーから読めます。chmod 600 %s を推奨します", path, path)


def load_config(explicit: str | None = None) -> Config:
    path = resolve_config_path(explicit)
    _warn_if_world_readable(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} の TOML 構文エラー: {exc}") from exc
    return parse_config(raw)
