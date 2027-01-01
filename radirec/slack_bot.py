"""Slack アプリ（Socket Mode）: /radirec コマンドとボタン操作."""

from __future__ import annotations

import logging
import shlex
from dataclasses import dataclass, field
from typing import Any, Callable

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from radirec.areas import AREAS, area_name, is_area_token
from radirec.config import SlackConfig
from radirec.formatting import (
    ACTION_CANCEL,
    ACTION_RESERVE,
    chunk_blocks,
    keyword_line,
    parse_reserve_value,
    plain_lines,
    program_blocks,
    reservation_blocks,
    reservation_line,
)
from radirec.guide import GuideError
from radirec.models import Program
from radirec.scheduler import tomorrow_message
from radirec.service import RadirecService, ServiceError

logger = logging.getLogger(__name__)

COMMAND = "/radirec"
MAX_SEARCH_RESULTS = 80

HELP_TEXT = """*radirec の使い方*
`/radirec guide <局> [日付] [エリア]` 番組表（例: `guide TBS 明日`, `guide ABC 明日 大阪`）
`/radirec search <語> [局] [エリア]` 1週間分の番組をタイトル・出演者・タグで検索
`/radirec rec <局> <日付> <時刻> [エリア]` 指定時刻に放送中の番組を予約（例: `rec LFR 明日 25:00`）
`/radirec list` 録音予定の一覧
`/radirec tomorrow` 明日の録音予定
`/radirec cancel <予約ID>` 予約の取消
`/radirec kw list` / `kw add <語> [局]` / `kw del <ID>` 自動録音キーワード
`/radirec stations [エリア]` 放送局ID一覧
`/radirec areas` エリアID一覧
日付: 今日, 明日, あさって, +3, 1230, 12/30, 20261230 　空白を含む語は "..." で囲む
エリア: JP27 や 大阪 のように指定（省略時は設定ファイルのエリア。他エリアは radiko プレミアム会員のみ）"""


@dataclass(frozen=True)
class Reply:
    text: str
    blocks: list[dict[str, Any]] | None = field(default=None)


def _split_area(args: list[str], required: int) -> tuple[list[str], str]:
    """必須引数より多いとき、最後の引数がエリア指定ならそれを切り出す."""
    if len(args) > required and is_area_token(args[-1]):
        return args[:-1], args[-1]
    return args, ""


def _resolve_area(service: RadirecService, area_text: str) -> str:
    """エリア指定があれば JP 形式に、なければ空文字（既定エリア）."""
    return service.resolve_area(area_text) if area_text else ""


def _area_suffix(area: str) -> str:
    return f"（{area_name(area)} {area}）" if area else ""


def _program_replies(
    header: str, programs: tuple[Program, ...], service: RadirecService, area: str = ""
) -> list[Reply]:
    if not programs:
        return [Reply(f"{header}: 該当する番組はありません")]
    reserved = frozenset(
        (r.station_id, r.start.isoformat()) for r in service.upcoming()
    )
    return [
        Reply(header, chunk)
        for chunk in chunk_blocks(header, program_blocks(programs, reserved, area))
    ]


def _cmd_guide(service: RadirecService, args: list[str]) -> list[Reply]:
    args, area_text = _split_area(args, 1)
    if not args:
        raise ServiceError("局を指定してください（例: `guide TBS 明日`）")
    area = _resolve_area(service, area_text)
    day_text = args[1] if len(args) > 1 else "今日"
    programs = service.guide_for(args[0], day_text, area)
    return _program_replies(f"番組表 {args[0]} {day_text}{_area_suffix(area)}", programs, service, area)


def _cmd_search(service: RadirecService, args: list[str]) -> list[Reply]:
    args, area_text = _split_area(args, 1)
    if not args:
        raise ServiceError("検索語を指定してください")
    area = _resolve_area(service, area_text)
    programs = service.search(args[0], args[1] if len(args) > 1 else "", area)
    header = f"「{args[0]}」の検索結果 {len(programs)} 件{_area_suffix(area)}"
    if len(programs) > MAX_SEARCH_RESULTS:
        header += f"（先頭 {MAX_SEARCH_RESULTS} 件を表示）"
    return _program_replies(header, programs[:MAX_SEARCH_RESULTS], service, area)


def _cmd_rec(service: RadirecService, args: list[str]) -> list[Reply]:
    args, area_text = _split_area(args, 3)
    if len(args) < 3:
        raise ServiceError("`rec <局> <日付> <時刻> [エリア]` の形式で指定してください")
    res, is_new = service.reserve_at(args[0], args[1], args[2], area_text)
    prefix = "予約しました" if is_new else "すでに予約済みです"
    return [Reply(f":ok_hand: {prefix}\n{reservation_line(res)}")]


def _cmd_list(service: RadirecService, args: list[str]) -> list[Reply]:
    reservations = service.upcoming()
    header = f"録音予定 {len(reservations)} 件"
    return [Reply(header, chunk) for chunk in chunk_blocks(header, reservation_blocks(reservations))]


def _cmd_cancel(service: RadirecService, args: list[str]) -> list[Reply]:
    if not args or not args[0].isdigit():
        raise ServiceError("予約IDを数字で指定してください（`list` で確認できます）")
    res = service.cancel(int(args[0]))
    return [Reply(f":wastebasket: 取り消しました\n{reservation_line(res)}")]


def _cmd_keyword(service: RadirecService, args: list[str]) -> list[Reply]:
    sub = args[0] if args else "list"
    if sub == "add":
        if len(args) < 2:
            raise ServiceError("`kw add <語> [局]` の形式で指定してください")
        keyword = service.add_keyword(args[1], args[2] if len(args) > 2 else "")
        created = service.apply_keywords()
        lines = "\n".join(reservation_line(r) for r in created)
        return [Reply(f":key: キーワード登録 {keyword_line(keyword)}\n新規予約 {len(created)} 件\n{lines}")]
    if sub in ("del", "rm", "remove"):
        if len(args) < 2 or not args[1].isdigit():
            raise ServiceError("`kw del <ID>` の形式で指定してください")
        service.remove_keyword(int(args[1]))
        return [Reply(f":wastebasket: キーワード [{args[1]}] を削除しました（既存の予約は残ります）")]
    if sub == "list":
        text = plain_lines((keyword_line(k) for k in service.keywords()), "キーワードは未登録です")
        return [Reply(f"*自動録音キーワード*\n{text}")]
    raise ServiceError(f"kw のサブコマンドが不正です: {sub}")


def _cmd_stations(service: RadirecService, args: list[str]) -> list[Reply]:
    area = _resolve_area(service, args[0] if args else "")
    stations = service.stations(area)
    header = f"*放送局*{_area_suffix(area)}"
    return [Reply(header + "\n" + "\n".join(f"`{sid}` {name}" for sid, name in stations))]


def _cmd_areas(service: RadirecService, args: list[str]) -> list[Reply]:
    lines = "\n".join(f"`{area}` {name}" for area, name in AREAS.items())
    return [Reply(f"*エリアID*（現在の既定: `{service.guide.area}`）\n{lines}")]


def _cmd_tomorrow(service: RadirecService, args: list[str]) -> list[Reply]:
    return [Reply(tomorrow_message(service))]


COMMANDS: dict[str, Callable[[RadirecService, list[str]], list[Reply]]] = {
    "guide": _cmd_guide,
    "search": _cmd_search,
    "rec": _cmd_rec,
    "list": _cmd_list,
    "cancel": _cmd_cancel,
    "kw": _cmd_keyword,
    "keyword": _cmd_keyword,
    "stations": _cmd_stations,
    "areas": _cmd_areas,
    "tomorrow": _cmd_tomorrow,
}


def handle_command(service: RadirecService, text: str) -> list[Reply]:
    try:
        tokens = shlex.split(text.strip())
    except ValueError:
        return [Reply("引用符 \" の対応が取れていません")]
    if not tokens or tokens[0] in ("help", "-h"):
        return [Reply(HELP_TEXT)]
    handler = COMMANDS.get(tokens[0])
    if handler is None:
        return [Reply(f"不明なコマンドです: {tokens[0]}\n\n{HELP_TEXT}")]
    try:
        return handler(service, tokens[1:])
    except ServiceError as exc:
        return [Reply(f":warning: {exc}")]
    except GuideError as exc:
        logger.error("番組表エラー: %s", exc)
        return [Reply(f":x: 番組表を取得できませんでした: {exc}")]


def handle_reserve_action(service: RadirecService, value: str) -> Reply:
    try:
        station_id, start_iso, area = parse_reserve_value(value)
        res, is_new = service.reserve_by_start(station_id, start_iso, area)
    except ServiceError as exc:
        return Reply(f":warning: {exc}")
    except (ValueError, KeyError) as exc:
        return Reply(f":x: ボタンの値が不正です: {exc}")
    prefix = "予約しました" if is_new else "すでに予約済みです"
    return Reply(f":ok_hand: {prefix}\n{reservation_line(res)}")


def handle_cancel_action(service: RadirecService, value: str) -> Reply:
    if not value.isdigit():
        return Reply(":x: ボタンの値が不正です")
    try:
        res = service.cancel(int(value))
    except ServiceError as exc:
        return Reply(f":warning: {exc}")
    return Reply(f":wastebasket: 取り消しました\n{reservation_line(res)}")


def create_app(config: SlackConfig, service: RadirecService) -> App:
    app = App(token=config.bot_token)

    @app.command(COMMAND)
    def on_command(ack: Callable[..., None], command: dict[str, Any], respond: Callable[..., None]) -> None:
        ack()  # 3 秒以内に応答が必要なので先に返す
        for reply in handle_command(service, command.get("text", "")):
            respond(text=reply.text, blocks=reply.blocks, response_type="ephemeral")

    @app.action(ACTION_RESERVE)
    def on_reserve(ack: Callable[..., None], action: dict[str, Any], respond: Callable[..., None]) -> None:
        ack()
        reply = handle_reserve_action(service, action.get("value", ""))
        respond(text=reply.text, response_type="ephemeral", replace_original=False)

    @app.action(ACTION_CANCEL)
    def on_cancel(ack: Callable[..., None], action: dict[str, Any], respond: Callable[..., None]) -> None:
        ack()
        reply = handle_cancel_action(service, action.get("value", ""))
        respond(text=reply.text, response_type="ephemeral", replace_original=False)

    return app


def start_socket_mode(config: SlackConfig, service: RadirecService) -> SocketModeHandler:
    handler = SocketModeHandler(create_app(config, service), config.app_token)
    handler.connect()  # バックグラウンドで接続（ブロックしない）
    logger.info("Slack Socket Mode 接続開始")
    return handler
