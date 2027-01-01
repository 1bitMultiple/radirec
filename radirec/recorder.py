"""radiko / らじる★らじる のライブ録音（ffmpeg）."""

from __future__ import annotations

import base64
import logging
import subprocess
import time as time_mod
import xml.etree.ElementTree as ET
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator

import requests

from radirec.config import NhkConfig, RadikoConfig, RecordingConfig
from radirec.models import JST

logger = logging.getLogger(__name__)

# http://radiko.jp/apps/js/playerCommon.js の固定キー
RADIKO_AUTH_KEY = "bcd151073c03b352e1ef2fd66c32209da9ca0afa"
RADIKO_AUTH1_URL = "https://radiko.jp/v2/api/auth1"
RADIKO_AUTH2_URL = "https://radiko.jp/v2/api/auth2"
RADIKO_LOGIN_URL = "https://radiko.jp/ap/member/webapi/member/login"
RADIKO_LOGOUT_URL = "https://radiko.jp/v4/api/member/logout"
RADIKO_STREAM_URL = "https://radiko.jp/v2/station/stream_smh_multi/{station}.xml"
NHK_CONFIG_URL = "https://www.nhk.or.jp/radio/config/config_web.xml"
NHK_STATION_TAGS = {"JOAK": "r1hls", "JOAK-FM": "fmhls"}

HTTP_TIMEOUT_SEC = 20
FFMPEG_EXTRA_TIMEOUT_SEC = 120
MIN_REMAINING_SEC = 60  # 残りがこれ未満なら再接続しない（終了マージンで吸収）
RETRY_WAIT_SEC = 5

_RADIKO_HEADERS = {
    "X-Radiko-App": "pc_html5",
    "X-Radiko-App-Version": "0.0.1",
    "X-Radiko-Device": "pc",
    "X-Radiko-User": "dummy_user",
}


class RecordError(Exception):
    """録音に失敗."""


# ffmpeg 7.1 は らじる★らじるのプレイリスト再取得で keep-alive 接続が失敗するため無効化する
NHK_INPUT_OPTIONS = ("-http_persistent", "0")


@dataclass(frozen=True)
class StreamSource:
    url: str
    headers: tuple[tuple[str, str], ...] = ()
    input_options: tuple[str, ...] = ()


def partial_key(offset: int, length: int) -> str:
    chunk = RADIKO_AUTH_KEY[offset:offset + length]
    return base64.b64encode(chunk.encode("ascii")).decode("ascii")


def select_radiko_stream(xml_text: str | bytes, areafree: bool) -> str:
    root = ET.fromstring(xml_text)
    flag = "1" if areafree else "0"
    for url in root.findall("url"):
        if url.get("areafree") != flag:
            continue
        create = (url.findtext("playlist_create_url") or "").strip()
        if create:
            return create
    raise RecordError(f"radiko のストリームURLが見つかりません (areafree={flag})")


def parse_nhk_stream_url(xml_text: str | bytes, area: str, tag: str) -> str:
    root = ET.fromstring(xml_text)
    for data in root.iter("data"):
        if (data.findtext("area") or "").strip() == area:
            url = (data.findtext(tag) or "").strip()
            if url:
                return url
    raise RecordError(f"らじる★らじるのストリームURLが見つかりません (area={area}, {tag})")


def build_ffmpeg_cmd(ffmpeg: str, source: StreamSource, seconds: int, output: Path) -> list[str]:
    cmd = [ffmpeg, "-nostdin", "-loglevel", "warning", "-fflags", "+discardcorrupt"]
    if source.headers:
        header_text = "".join(f"{k}: {v}\r\n" for k, v in source.headers)
        cmd += ["-headers", header_text]
    cmd += [
        *source.input_options,
        "-i", source.url,
        "-vn", "-acodec", "copy", "-bsf:a", "aac_adtstoasc",
        "-t", str(seconds), "-y", str(output),
    ]
    return cmd


def build_concat_cmd(ffmpeg: str, list_file: Path, output: Path) -> list[str]:
    return [
        ffmpeg, "-nostdin", "-loglevel", "error", "-f", "concat", "-safe", "0",
        "-i", str(list_file), "-c", "copy", "-y", str(output),
    ]


class RadikoClient:
    def __init__(self, config: RadikoConfig, session: requests.Session) -> None:
        self._config = config
        self._session = session

    def login(self) -> str:
        res = self._session.post(
            RADIKO_LOGIN_URL,
            data={"mail": self._config.mail, "pass": self._config.password},
            timeout=HTTP_TIMEOUT_SEC,
        )
        body = res.json() if res.content else {}
        session_id = body.get("radiko_session", "")
        if res.status_code != 200 or not session_id:
            message = body.get("error_message", f"HTTP {res.status_code}")
            raise RecordError(f"radiko プレミアムにログインできません: {message}")
        if str(body.get("areafree", "")) != "1":
            logger.warning("radiko プレミアム（エリアフリー）ではないアカウントです")
        return session_id

    def logout(self, session_id: str) -> None:
        try:
            self._session.post(
                RADIKO_LOGOUT_URL, data={"radiko_session": session_id}, timeout=HTTP_TIMEOUT_SEC
            )
        except requests.RequestException as exc:
            logger.warning("radiko ログアウトに失敗: %s", exc)

    def authorize(self, session_id: str = "") -> str:
        res1 = self._session.get(RADIKO_AUTH1_URL, headers=_RADIKO_HEADERS, timeout=HTTP_TIMEOUT_SEC)
        if res1.status_code != 200:
            raise RecordError(f"radiko auth1 失敗: HTTP {res1.status_code}")
        try:
            token = res1.headers["X-Radiko-AuthToken"]
            offset = int(res1.headers["X-Radiko-KeyOffset"])
            length = int(res1.headers["X-Radiko-KeyLength"])
        except (KeyError, ValueError) as exc:
            raise RecordError(f"radiko auth1 の応答が不正: {exc}") from exc
        headers = {
            **_RADIKO_HEADERS,
            "X-Radiko-AuthToken": token,
            "X-Radiko-PartialKey": partial_key(offset, length),
        }
        params = {"radiko_session": session_id} if session_id else {}
        res2 = self._session.get(
            RADIKO_AUTH2_URL, headers=headers, params=params, timeout=HTTP_TIMEOUT_SEC
        )
        # auth2 の応答は charset なしの UTF-8（requests の .text だと ISO-8859-1 で化ける）
        body = res2.content.decode("utf-8", errors="replace").strip()
        if res2.status_code != 200:
            raise RecordError(f"radiko auth2 失敗: HTTP {res2.status_code} {body}")
        logger.info("radiko 認証成功: %s", body)
        return token

    @contextmanager
    def open_stream(self, station_id: str) -> Iterator[StreamSource]:
        """認証済みの配信を返す。プレミアムはエリアフリーの権限がログイン中だけ有効なので、
        with を抜ける（録音が終わる）までログアウトしない."""
        session_id = self.login() if self._config.has_premium else ""
        try:
            token = self.authorize(session_id)
            res = self._session.get(
                RADIKO_STREAM_URL.format(station=station_id), timeout=HTTP_TIMEOUT_SEC
            )
            res.raise_for_status()
            url = select_radiko_stream(res.content, areafree=self._config.has_premium)
            yield StreamSource(url, (("X-Radiko-AuthToken", token),))
        finally:
            if session_id:
                self.logout(session_id)


class NhkClient:
    def __init__(self, config: NhkConfig, session: requests.Session) -> None:
        self._config = config
        self._session = session

    @contextmanager
    def open_stream(self, station_id: str) -> Iterator[StreamSource]:
        """らじる★らじるはログイン不要。RadikoClient と同じく with で使う."""
        tag = NHK_STATION_TAGS.get(station_id)
        if tag is None:
            raise RecordError(f"らじる★らじるに対応していない局です: {station_id}")
        res = self._session.get(NHK_CONFIG_URL, timeout=HTTP_TIMEOUT_SEC)
        res.raise_for_status()
        url = parse_nhk_stream_url(res.content, self._config.area, tag)
        yield StreamSource(url, input_options=NHK_INPUT_OPTIONS)


Runner = Callable[..., subprocess.CompletedProcess[str]]


class Recorder:
    def __init__(
        self,
        rec_config: RecordingConfig,
        radiko: RadikoClient,
        nhk: NhkClient,
        use_radiru: bool = True,
        runner: Runner = subprocess.run,
        now_fn: Callable[[], datetime] = lambda: datetime.now(JST),
        sleep_fn: Callable[[float], None] = time_mod.sleep,
    ) -> None:
        self._config = rec_config
        self._radiko = radiko
        self._nhk = nhk
        self._use_radiru = use_radiru
        self._run = runner
        self._now = now_fn
        self._sleep = sleep_fn

    def _open_stream(self, station_id: str) -> AbstractContextManager[StreamSource]:
        if self._use_radiru and station_id in NHK_STATION_TAGS:
            return self._nhk.open_stream(station_id)
        return self._radiko.open_stream(station_id)

    def _record_part(self, station_id: str, seconds: int, part: Path) -> None:
        with self._open_stream(station_id) as source:
            cmd = build_ffmpeg_cmd(self._config.ffmpeg, source, seconds, part)
            logger.info("録音開始 %s %d秒 -> %s", station_id, seconds, part)
            result = self._run(
                cmd, capture_output=True, text=True, timeout=seconds + FFMPEG_EXTRA_TIMEOUT_SEC
            )
        stderr_tail = result.stderr.strip()[-500:]
        if stderr_tail:
            logger.debug("ffmpeg 出力: %s", stderr_tail)
        if result.returncode != 0:
            raise RecordError(f"ffmpeg 終了コード {result.returncode}: {stderr_tail}")
        if not part.exists() or part.stat().st_size == 0:
            raise RecordError(
                f"ffmpeg は正常終了しましたが音声が保存されていません: {stderr_tail or '(出力なし)'}"
            )

    def record(self, station_id: str, end_at: datetime, output: Path) -> Path:
        """end_at まで録音する。途中で切れたら再接続して分割ファイルを結合する."""
        output.parent.mkdir(parents=True, exist_ok=True)
        parts: list[Path] = []
        errors: list[str] = []
        attempt = 0
        while attempt <= self._config.max_retries:
            remaining = int((end_at - self._now()).total_seconds())
            if remaining < MIN_REMAINING_SEC and parts:
                break
            if remaining <= 0:
                break
            part = output.with_name(f"{output.stem}.part{attempt}{output.suffix}")
            try:
                self._record_part(station_id, remaining, part)
            except (RecordError, requests.RequestException, ET.ParseError,
                    subprocess.TimeoutExpired, OSError) as exc:
                errors.append(str(exc))
                logger.warning("録音エラー (%s, 試行%d): %s", station_id, attempt + 1, exc)
            if part.exists() and part.stat().st_size > 0:
                parts.append(part)
            if end_at - self._now() < timedelta(seconds=MIN_REMAINING_SEC):
                break
            attempt += 1
            self._sleep(RETRY_WAIT_SEC)
        if not parts:
            raise RecordError(f"{station_id} の録音に失敗しました: {' / '.join(errors[-3:])}")
        return self._finalize(parts, output)

    def _finalize(self, parts: list[Path], output: Path) -> Path:
        if len(parts) == 1:
            parts[0].replace(output)
            return output
        list_file = output.with_suffix(".txt")
        list_file.write_text(
            "".join(f"file '{p.resolve()}'\n" for p in parts), encoding="utf-8"
        )
        result = self._run(
            build_concat_cmd(self._config.ffmpeg, list_file, output),
            capture_output=True, text=True, timeout=FFMPEG_EXTRA_TIMEOUT_SEC * 5,
        )
        if result.returncode != 0:
            raise RecordError(f"分割ファイルの結合に失敗: {result.stderr.strip()[-500:]}")
        for p in (*parts, list_file):
            p.unlink(missing_ok=True)
        logger.info("%d 個に分割された録音を結合しました: %s", len(parts), output)
        return output
