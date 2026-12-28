"""m4a へ番組情報・番組画像を書き込む（旧 writeTag.py の後継）."""

from __future__ import annotations

import logging
from pathlib import Path

import requests
from mutagen.mp4 import MP4, MP4Cover

from radirec.models import Reservation

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_SEC = 20
STATION_LOGO_URL = "https://radiko.jp/v2/static/station/logo/{station}/224x100.png"
MAX_DESCRIPTION_LEN = 4000


def detect_image_format(data: bytes) -> int | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return MP4Cover.FORMAT_PNG
    if data.startswith(b"\xff\xd8\xff"):
        return MP4Cover.FORMAT_JPEG
    return None


def build_tags(res: Reservation) -> dict[str, list[object]]:
    """MP4 タグ辞書（旧スクリプトと同じく アルバム=番組名, タイトル=放送日）."""
    day = res.start.strftime("%Y-%m-%d")
    tags: dict[str, list[object]] = {
        "\xa9alb": [res.title],
        "\xa9nam": [res.start.strftime("%Y年%m月%d日")],
        "\xa9day": [day],
        "\xa9gen": ["Radio"],
        "\xa9cmt": [f"{res.station_name or res.station_id} {res.start:%Y-%m-%d %H:%M}"],
        "pcst": [True],
    }
    if res.performer:
        tags["\xa9ART"] = [res.performer]
        tags["aART"] = [res.performer]
    if res.description:
        tags["desc"] = [res.description[:MAX_DESCRIPTION_LEN]]
    return tags


def fetch_image(urls: tuple[str, ...], session: requests.Session) -> bytes | None:
    for url in urls:
        if not url:
            continue
        try:
            res = session.get(url, timeout=HTTP_TIMEOUT_SEC)
            res.raise_for_status()
        except requests.RequestException as exc:
            logger.warning("番組画像を取得できません %s: %s", url, exc)
            continue
        if detect_image_format(res.content) is not None:
            return res.content
        logger.warning("未対応の画像形式です: %s", url)
    return None


def write_tags(path: Path, res: Reservation, image: bytes | None) -> None:
    mp4 = MP4(str(path))
    if mp4.tags is None:
        mp4.add_tags()
    for key, value in build_tags(res).items():
        mp4.tags[key] = value
    if image is not None:
        image_format = detect_image_format(image)
        if image_format is not None:
            mp4.tags["covr"] = [MP4Cover(image, imageformat=image_format)]
    mp4.save()


def tag_file(path: Path, res: Reservation, session: requests.Session) -> None:
    logo = STATION_LOGO_URL.format(station=res.station_id)
    image = fetch_image((res.image_url, logo), session)
    write_tags(path, res, image)
    logger.info("タグを書き込みました: %s", path.name)
