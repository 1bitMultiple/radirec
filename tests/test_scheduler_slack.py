from datetime import datetime, time, timedelta

import pytest

from radirec.config import ConfigError, parse_config
from radirec.formatting import ACTION_CANCEL, ACTION_RESERVE, chunk_blocks, reserve_value
from radirec.guide import parse_guide_xml
from radirec.models import JST, STATUS_RECORDING
from radirec.scheduler import Scheduler, should_notify, tomorrow_message
from radirec.service import RadirecService
from radirec.slack_bot import handle_cancel_action, handle_command, handle_reserve_action

from conftest import GUIDE_XML, NOW, RecordingNotifier

PROGRAMS = parse_guide_xml(GUIDE_XML)


class FakePipeline:
    def __init__(self) -> None:
        self.ran: list[int] = []
        self.retried = 0

    def run(self, res):
        self.ran.append(res.id)

    def retry_uploads(self) -> None:
        self.retried += 1


def make_scheduler(config, service):
    notifier = RecordingNotifier()
    pipeline = FakePipeline()
    scheduler = Scheduler(config, service, pipeline, notifier, spawn=lambda f: f())  # type: ignore[arg-type]
    return scheduler, pipeline, notifier


# ---- scheduler ----
def test_should_notify_once_per_day():
    at = time(20, 0)
    assert not should_notify(datetime(2026, 12, 28, 19, 59, tzinfo=JST), at, None)
    assert should_notify(datetime(2026, 12, 28, 20, 0, tzinfo=JST), at, "2026-12-27")
    assert not should_notify(datetime(2026, 12, 28, 21, 0, tzinfo=JST), at, "2026-12-28")


def test_start_due_spawns_pipeline_and_marks_recording(config, service: RadirecService):
    scheduler, pipeline, _ = make_scheduler(config, service)
    res, _ = service.reserve_at("TBS", "今日", "0900")

    started = scheduler.start_due(datetime(2026, 12, 28, 8, 29, 30, tzinfo=JST))

    assert [r.id for r in started] == [res.id] and pipeline.ran == [res.id]
    assert service.store.get_reservation(res.id).status == STATUS_RECORDING
    assert scheduler.start_due(datetime(2026, 12, 28, 8, 30, tzinfo=JST)) == ()


def test_refresh_creates_keyword_reservations_and_notifies(config, service: RadirecService):
    scheduler, pipeline, notifier = make_scheduler(config, service)
    service.add_keyword("ふらっと")

    scheduler.refresh_if_needed(NOW)
    scheduler.refresh_if_needed(NOW + timedelta(minutes=1))  # 間隔内は何もしない

    assert len(service.upcoming()) == 2
    assert "2 件を自動予約" in notifier.messages[0] and len(notifier.messages) == 1
    assert pipeline.retried == 1


def test_notify_sends_tomorrow_message_once(config, service: RadirecService):
    scheduler, _, notifier = make_scheduler(config, service)
    evening = datetime(2026, 12, 28, 20, 0, tzinfo=JST)

    scheduler.notify_if_needed(evening)
    scheduler.notify_if_needed(evening + timedelta(minutes=5))

    assert sum("明日 12/29 の録音予定" in m for m in notifier.messages) == 1
    assert "録音予定はありません" in tomorrow_message(service)


def test_tick_and_recover(config, service: RadirecService):
    scheduler, _, _ = make_scheduler(config, service)
    res, _ = service.reserve_at("TBS", "今日", "0900")
    service.store.update_status(res.id, STATUS_RECORDING)

    scheduler.recover()
    scheduler.tick()

    assert service.store.get_reservation(res.id).status == "scheduled"


# ---- slack ----
def test_help_and_unknown_command(service: RadirecService):
    assert "使い方" in handle_command(service, "")[0].text
    assert "不明なコマンド" in handle_command(service, "foo")[0].text
    assert "引用符" in handle_command(service, 'search "abc')[0].text


def test_guide_command_returns_buttons_and_marks_reserved(service: RadirecService):
    service.reserve_at("TBS", "今日", "0900")

    replies = handle_command(service, "guide TBS 今日")

    blocks = replies[0].blocks
    buttons = [b["accessory"]["action_id"] for b in blocks if "accessory" in b]
    assert buttons == [ACTION_RESERVE] * 3
    assert any(b["text"]["text"].startswith("✅") for b in blocks)


def test_search_rec_list_cancel_flow(service: RadirecService):
    assert "検索結果 2 件" in handle_command(service, "search ふらっと TBS")[0].text
    assert "該当する番組はありません" in handle_command(service, "search マイあさ")[0].text
    assert "予約しました" in handle_command(service, "rec TBS 今日 1000")[0].text
    assert "すでに予約済み" in handle_command(service, "rec TBS 今日 10:30")[0].text

    listing = handle_command(service, "list")[0]
    assert "録音予定 1 件" in listing.text
    cancel_id = listing.blocks[1]["accessory"]["value"]
    assert listing.blocks[1]["accessory"]["action_id"] == ACTION_CANCEL
    assert "取り消しました" in handle_command(service, f"cancel {cancel_id}")[0].text
    assert ":warning:" in handle_command(service, "cancel abc")[0].text
    assert ":warning:" in handle_command(service, "rec TBS")[0].text


def test_keyword_commands(service: RadirecService):
    added = handle_command(service, 'kw add "パンサー向井" TBS')[0].text
    assert "キーワード登録" in added and "新規予約 2 件" in added
    assert "パンサー向井" in handle_command(service, "kw list")[0].text
    keyword_id = service.keywords()[0].id
    assert "削除しました" in handle_command(service, f"kw del {keyword_id}")[0].text
    assert "未登録" in handle_command(service, "kw")[0].text
    assert ":warning:" in handle_command(service, "kw zzz")[0].text


def test_stations_and_tomorrow(service: RadirecService):
    assert "`TBS`" in handle_command(service, "stations")[0].text
    assert "明日" in handle_command(service, "tomorrow")[0].text


def test_button_actions(service: RadirecService):
    ok = handle_reserve_action(service, reserve_value(PROGRAMS[2]))
    assert "予約しました" in ok.text
    assert ":x:" in handle_reserve_action(service, "not json").text
    assert ":warning:" in handle_reserve_action(service, reserve_value(PROGRAMS[0])).text  # 終了済み

    res_id = service.upcoming()[0].id
    assert "取り消しました" in handle_cancel_action(service, str(res_id)).text
    assert ":warning:" in handle_cancel_action(service, str(res_id)).text
    assert ":x:" in handle_cancel_action(service, "x").text


def test_chunk_blocks_respects_slack_limit():
    blocks = [{"type": "section"}] * 100
    chunks = chunk_blocks("h", blocks)
    assert all(len(c) <= 45 for c in chunks) and sum(len(c) - 1 for c in chunks) == 100


# ---- config ----
def test_config_defaults_and_validation():
    config = parse_config({"slack": {"notify_time": "21:30"}})
    assert config.radiko.area == "JP13" and not config.radiko.has_premium
    assert config.slack.notify_time == time(21, 30) and not config.slack.can_post

    with pytest.raises(ConfigError, match="mail と password"):
        parse_config({"radiko": {"mail": "a@b"}})
    with pytest.raises(ConfigError, match="型"):
        parse_config({"recording": {"margin_before_sec": "60"}})
    with pytest.raises(ConfigError, match="HH:MM"):
        parse_config({"slack": {"notify_time": "8pm"}})
    with pytest.raises(ConfigError, match="xapp-"):
        parse_config({"slack": {"app_token": "xoxb-1"}})
    with pytest.raises(ConfigError, match="テーブル"):
        parse_config({"radiko": "x"})
