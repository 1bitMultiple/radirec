"""エントリポイント: 常駐 (run) と CLI 操作."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from dataclasses import dataclass, replace
from datetime import timedelta
from types import FrameType

import requests

from radirec.areas import AREAS
from radirec.config import Config, ConfigError, load_config
from radirec.formatting import keyword_line, program_line, reservation_line
from radirec.guide import GuideClient, GuideError
from radirec.models import SOURCE_MANUAL, Program
from radirec.notifier import create_notifier
from radirec.pipeline import Pipeline
from radirec.recorder import NhkClient, RadikoClient, Recorder
from radirec.scheduler import Scheduler, tomorrow_message
from radirec.service import RadirecService, ServiceError
from radirec.store import Store

logger = logging.getLogger("radirec")


@dataclass(frozen=True)
class App:
    config: Config
    service: RadirecService
    pipeline: Pipeline


def build_app(config: Config) -> App:
    session = requests.Session()
    store = Store(config.db_path)
    guide = GuideClient(config.radiko.area, session)
    service = RadirecService(store, guide, config.guide_days, areafree=config.radiko.has_premium)
    recorder = Recorder(
        config.recording,
        RadikoClient(config.radiko, session),
        NhkClient(config.nhk, session),
        use_radiru=config.nhk.use_radiru,
    )
    pipeline = Pipeline(config, store, recorder, create_notifier(config.slack), session)
    return App(config, service, pipeline)


def cmd_run(app: App, _args: argparse.Namespace) -> int:
    notifier = create_notifier(app.config.slack)
    scheduler = Scheduler(app.config, app.service, app.pipeline, notifier)
    stop = threading.Event()

    def on_signal(signum: int, _frame: FrameType | None) -> None:
        logger.info("シグナル %d を受信、停止します", signum)
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    handler = None
    if app.config.slack.can_listen:
        from radirec.slack_bot import start_socket_mode

        handler = start_socket_mode(app.config.slack, app.service)
    else:
        logger.warning("slack.app_token / bot_token 未設定のため Slack コマンドは無効です")
    try:
        scheduler.run_forever(stop)
    finally:
        if handler is not None:
            handler.close()
    return 0


def cmd_guide(app: App, args: argparse.Namespace) -> int:
    _print_programs(app.service.guide_for(args.station, args.day, args.area or ""))
    return 0


def cmd_search(app: App, args: argparse.Namespace) -> int:
    _print_programs(app.service.search(args.word, args.station or "", args.area or ""))
    return 0


def cmd_stations(app: App, args: argparse.Namespace) -> int:
    for station_id, name in app.service.stations(args.area or ""):
        print(f"{station_id}\t{name}")
    return 0


def cmd_areas(app: App, _args: argparse.Namespace) -> int:
    for area, name in AREAS.items():
        print(f"{area}\t{name}")
    return 0


def cmd_reserve(app: App, args: argparse.Namespace) -> int:
    res, is_new = app.service.reserve_at(args.station, args.day, args.time, args.area or "")
    print(("予約しました: " if is_new else "予約済み: ") + reservation_line(res))
    return 0


def cmd_list(app: App, _args: argparse.Namespace) -> int:
    for res in app.service.upcoming():
        print(reservation_line(res))
    return 0


def cmd_cancel(app: App, args: argparse.Namespace) -> int:
    print("取り消しました: " + reservation_line(app.service.cancel(args.id)))
    return 0


def cmd_keyword(app: App, args: argparse.Namespace) -> int:
    if args.action == "add":
        print("登録: " + keyword_line(app.service.add_keyword(args.value, args.station or "")))
        for res in app.service.apply_keywords():
            print("自動予約: " + reservation_line(res))
    elif args.action == "del":
        app.service.remove_keyword(int(args.value))
        print(f"削除: [{args.value}]")
    else:
        for keyword in app.service.keywords():
            print(keyword_line(keyword))
    return 0


def cmd_record(app: App, args: argparse.Namespace) -> int:
    """今すぐ N 分録音（動作確認用）。番組表から番組情報を引いてタグに使う.

    他エリアの局は --area でエリアを指定すると、そのエリアの番組表から番組情報を引く。
    """
    area = app.service.resolve_area(args.area or "")
    now = app.service.now()
    current = app.service.guide.find_at(args.station, now, area=area)
    program = Program(
        station_id=args.station,
        station_name=current.station_name if current else args.station,
        prog_id=current.prog_id if current else "",
        start=now,
        end=now + timedelta(minutes=args.minutes),
        title=current.title if current else f"{args.station} 手動録音",
        performer=current.performer if current else "",
        description=current.description if current else "",
        image_url=current.image_url if current else "",
        tags=current.tags if current else (),
    )
    res, _ = app.service.store.add_reservation(program, SOURCE_MANUAL)
    config = app.config
    if args.no_upload:
        config = replace(config, upload=replace(config.upload, enabled=False))
    result = app.pipeline.with_config(config).run(res)
    print(("成功: " if result.ok else "失敗: ") + result.message)
    return 0 if result.ok else 1


def cmd_notify(app: App, _args: argparse.Namespace) -> int:
    app.service.apply_keywords()
    message = tomorrow_message(app.service)
    create_notifier(app.config.slack).post(message)
    print(message)
    return 0


def cmd_idle_check(app: App, args: argparse.Namespace) -> int:
    """再起動してよければ 0、録音中・録音直前・アップロード中なら 1 を返す."""
    lead = timedelta(minutes=args.window_min, seconds=app.config.recording.margin_before_sec)
    busy = app.service.store.busy_reservations(app.service.now(), lead)
    if busy:
        print(f"再起動できません（処理中/直前の予約 {len(busy)} 件）")
        for res in busy:
            print(f"  {res.status}: " + reservation_line(res))
        return 1
    print("再起動できます")
    if args.notify:
        create_notifier(app.config.slack).post(":arrows_counterclockwise: メンテナンスのため再起動します")
    return 0


def _print_programs(programs: tuple[Program, ...]) -> None:
    if not programs:
        print("該当する番組はありません")
    for p in programs:
        print(program_line(p))


def _add_area_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-a", "--area",
        help="エリア（JP27 や 大阪）。省略時は設定ファイルのエリア。他エリアはプレミアム会員のみ",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="radirec", description="radiko / らじる★らじる 自動録音")
    parser.add_argument("-c", "--config", help="設定ファイルのパス")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run", help="常駐（スケジューラ + Slack）").set_defaults(func=cmd_run)

    p = sub.add_parser("guide", help="番組表")
    p.add_argument("station")
    p.add_argument("day", nargs="?", default="今日")
    _add_area_option(p)
    p.set_defaults(func=cmd_guide)

    p = sub.add_parser("search", help="番組検索")
    p.add_argument("word")
    p.add_argument("station", nargs="?")
    _add_area_option(p)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("reserve", help="指定時刻の番組を予約")
    p.add_argument("station")
    p.add_argument("day")
    p.add_argument("time")
    _add_area_option(p)
    p.set_defaults(func=cmd_reserve)

    p = sub.add_parser("stations", help="放送局ID一覧")
    _add_area_option(p)
    p.set_defaults(func=cmd_stations)

    sub.add_parser("areas", help="エリアID一覧").set_defaults(func=cmd_areas)

    sub.add_parser("list", help="録音予定").set_defaults(func=cmd_list)

    p = sub.add_parser("cancel", help="予約取消")
    p.add_argument("id", type=int)
    p.set_defaults(func=cmd_cancel)

    p = sub.add_parser("keyword", help="自動録音キーワード")
    p.add_argument("action", choices=("list", "add", "del"))
    p.add_argument("value", nargs="?")
    p.add_argument("station", nargs="?")
    p.set_defaults(func=cmd_keyword)

    p = sub.add_parser("record", help="今すぐ録音（動作確認用）")
    p.add_argument("station")
    p.add_argument("minutes", type=int)
    p.add_argument("--no-upload", action="store_true")
    _add_area_option(p)
    p.set_defaults(func=cmd_record)

    sub.add_parser("notify", help="明日の録音予定を Slack に送信").set_defaults(func=cmd_notify)

    p = sub.add_parser("idle-check", help="再起動してよいか判定（0=可, 1=不可）")
    p.add_argument("--window-min", type=int, default=30, help="この分数以内に始まる録音があれば不可")
    p.add_argument("--notify", action="store_true", help="可のとき Slack に再起動を通知")
    p.set_defaults(func=cmd_idle_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.command == "keyword" and args.action in ("add", "del") and not args.value:
        print("keyword add/del には値が必要です", file=sys.stderr)
        return 2
    try:
        app = build_app(load_config(args.config))
        return args.func(app, args)
    except (ConfigError, ServiceError, GuideError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
