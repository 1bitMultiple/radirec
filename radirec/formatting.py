"""Slack / CLI 向けの表示整形（純粋関数）."""

from __future__ import annotations

import json
from typing import Any, Iterable, Sequence

from radirec.models import SOURCE_KEYWORD, Keyword, Program, Reservation

WEEKDAYS = "月火水木金土日"
MAX_BLOCKS_PER_MESSAGE = 45  # Slack の上限 50 に余裕を持たせる
ACTION_RESERVE = "reserve_program"
ACTION_CANCEL = "cancel_reservation"


def fmt_day(moment: Any) -> str:
    return f"{moment:%m/%d}({WEEKDAYS[moment.weekday()]})"


def fmt_span(start: Any, end: Any) -> str:
    return f"{fmt_day(start)} {start:%H:%M}-{end:%H:%M}"


def program_line(p: Program) -> str:
    pfm = f" / {p.performer}" if p.performer else ""
    return f"{fmt_span(p.start, p.end)} [{p.station_name or p.station_id}] {p.title}{pfm}"


def reservation_line(r: Reservation) -> str:
    mark = "🔑" if r.source == SOURCE_KEYWORD else "📌"
    return f"{mark} [{r.id}] {fmt_span(r.start, r.end)} [{r.station_name or r.station_id}] {r.title}"


def keyword_line(k: Keyword) -> str:
    scope = k.station_id or "全局"
    return f"[{k.id}] {k.word}（{scope}）"


def reserve_value(p: Program, area: str = "") -> str:
    data = {"s": p.station_id, "t": p.start.isoformat()}
    return json.dumps({**data, "a": area} if area else data)


def parse_reserve_value(value: str) -> tuple[str, str, str]:
    """(局ID, 開始時刻, エリア)。エリアのない旧形式のボタンは既定エリア（空文字）."""
    data = json.loads(value)
    return str(data["s"]), str(data["t"]), str(data.get("a", ""))


def _section(text: str, button: dict[str, Any] | None = None) -> dict[str, Any]:
    block: dict[str, Any] = {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}
    if button is not None:
        block["accessory"] = button
    return block


def _button(label: str, action_id: str, value: str, style: str | None = None) -> dict[str, Any]:
    button: dict[str, Any] = {
        "type": "button",
        "text": {"type": "plain_text", "text": label},
        "action_id": action_id,
        "value": value,
    }
    if style:
        button["style"] = style
    return button


def program_blocks(
    programs: Sequence[Program],
    reserved: frozenset[tuple[str, str]] = frozenset(),
    area: str = "",
) -> list[dict[str, Any]]:
    blocks = []
    for p in programs:
        key = (p.station_id, p.start.isoformat())
        if key in reserved:
            blocks.append(_section(f"✅ {program_line(p)}"))
        else:
            blocks.append(_section(program_line(p), _button("録音予約", ACTION_RESERVE, reserve_value(p, area))))
    return blocks


def reservation_blocks(reservations: Sequence[Reservation]) -> list[dict[str, Any]]:
    return [
        _section(reservation_line(r), _button("取消", ACTION_CANCEL, str(r.id), "danger"))
        for r in reservations
    ]


def chunk_blocks(
    header: str, blocks: list[dict[str, Any]]
) -> list[list[dict[str, Any]]]:
    """ヘッダー付きで Slack 1 メッセージの上限ごとに分割する."""
    head = _section(f"*{header}*")
    if not blocks:
        return [[head]]
    size = MAX_BLOCKS_PER_MESSAGE - 1
    return [
        [head, *blocks[i:i + size]] for i in range(0, len(blocks), size)
    ]


def plain_lines(lines: Iterable[str], empty: str) -> str:
    text = "\n".join(lines)
    return text or empty
