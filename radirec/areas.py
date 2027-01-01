"""radiko のエリアID（JP1〜JP47）と都道府県名の対応."""

from __future__ import annotations

import re

_PREFECTURES = (
    "北海道", "青森", "岩手", "宮城", "秋田", "山形", "福島", "茨城", "栃木", "群馬",
    "埼玉", "千葉", "東京", "神奈川", "新潟", "富山", "石川", "福井", "山梨", "長野",
    "岐阜", "静岡", "愛知", "三重", "滋賀", "京都", "大阪", "兵庫", "奈良", "和歌山",
    "鳥取", "島根", "岡山", "広島", "山口", "徳島", "香川", "愛媛", "高知", "福岡",
    "佐賀", "長崎", "熊本", "大分", "宮崎", "鹿児島", "沖縄",
)

AREAS: dict[str, str] = {f"JP{i}": name for i, name in enumerate(_PREFECTURES, start=1)}
_BY_NAME: dict[str, str] = {name: area for area, name in AREAS.items()}
_AREA_ID_RE = re.compile(r"^JP(\d{1,2})$", re.IGNORECASE)
_SUFFIXES = ("都", "府", "県")


def _lookup(text: str) -> str | None:
    wanted = text.strip()
    match = _AREA_ID_RE.match(wanted)
    if match:
        area = f"JP{int(match[1])}"
        return area if area in AREAS else None
    if wanted in _BY_NAME:
        return _BY_NAME[wanted]
    if wanted.endswith(_SUFFIXES):
        return _BY_NAME.get(wanted[:-1])
    return None


def is_area_token(text: str) -> bool:
    return _lookup(text) is not None


def resolve_area(text: str) -> str:
    """JP27 / jp27 / 大阪 / 大阪府 → JP27."""
    area = _lookup(text)
    if area is None:
        raise ValueError(f"エリアが不正です: {text}（JP1〜JP47 か都道府県名で指定してください）")
    return area


def area_name(area: str) -> str:
    return AREAS.get(area, area)
