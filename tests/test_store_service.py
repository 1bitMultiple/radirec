from datetime import date, datetime, timedelta

import pytest

from radirec.guide import parse_guide_xml
from radirec.models import (
    JST,
    SOURCE_KEYWORD,
    SOURCE_MANUAL,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_RECORDED,
    STATUS_RECORDING,
    STATUS_SCHEDULED,
)
from radirec.service import RadirecService, ServiceError, parse_day, parse_hhmm
from radirec.store import Store

from conftest import GUIDE_XML, NOW

PROGRAMS = parse_guide_xml(GUIDE_XML)
TODAY = date(2026, 12, 28)


# ---- store ----
def test_add_reservation_is_idempotent(store: Store):
    first, is_new1 = store.add_reservation(PROGRAMS[1], SOURCE_MANUAL)
    second, is_new2 = store.add_reservation(PROGRAMS[1], SOURCE_KEYWORD)

    assert is_new1 and not is_new2
    assert first.id == second.id and second.source == SOURCE_MANUAL


def test_cancelled_keyword_reservation_is_not_revived_but_manual_is(store: Store):
    res, _ = store.add_reservation(PROGRAMS[1], SOURCE_KEYWORD)
    assert store.cancel(res.id)

    again, is_new = store.add_reservation(PROGRAMS[1], SOURCE_KEYWORD)
    assert not is_new and again.status == STATUS_CANCELLED

    revived, is_new = store.add_reservation(PROGRAMS[1], SOURCE_MANUAL)
    assert is_new and revived.status == STATUS_SCHEDULED


def test_due_reservations_uses_lead_time_and_skips_finished(store: Store):
    store.add_reservation(PROGRAMS[0], SOURCE_MANUAL)  # 5:00-6:30 終了済み
    store.add_reservation(PROGRAMS[2], SOURCE_MANUAL)  # 8:30 開始

    assert store.due_reservations(datetime(2026, 12, 28, 8, 28, tzinfo=JST), timedelta(minutes=1)) == ()
    due = store.due_reservations(datetime(2026, 12, 28, 8, 29, tzinfo=JST), timedelta(minutes=1))
    assert [r.title for r in due] == [PROGRAMS[2].title]


def test_recover_interrupted(store: Store):
    airing, _ = store.add_reservation(PROGRAMS[2], SOURCE_MANUAL)
    finished, _ = store.add_reservation(PROGRAMS[0], SOURCE_MANUAL)
    store.update_status(airing.id, STATUS_RECORDING)
    store.update_status(finished.id, STATUS_RECORDING)

    store.recover_interrupted(datetime(2026, 12, 28, 9, 0, tzinfo=JST))

    assert store.get_reservation(airing.id).status == STATUS_SCHEDULED
    assert store.get_reservation(finished.id).status == STATUS_FAILED


def test_keywords_crud_and_meta(store: Store):
    k = store.add_keyword(" 伊集院 ")
    assert store.add_keyword("伊集院").id == k.id
    assert [x.word for x in store.list_keywords()] == ["伊集院"]
    assert store.remove_keyword(k.id) and not store.remove_keyword(k.id)
    with pytest.raises(ValueError):
        store.add_keyword("  ")
    store.set_meta("a", "1")
    store.set_meta("a", "2")
    assert store.get_meta("a") == "2" and store.get_meta("b") is None


# ---- parsing helpers ----
@pytest.mark.parametrize("text,expected", [
    ("今日", TODAY), ("明日", date(2026, 12, 29)), ("あさって", date(2026, 12, 30)),
    ("+3", date(2026, 12, 31)), ("20270102", date(2027, 1, 2)), ("1230", date(2026, 12, 30)),
    ("12/30", date(2026, 12, 30)), ("1/3", date(2027, 1, 3)), ("0103", date(2027, 1, 3)),
])
def test_parse_day(text, expected):
    assert parse_day(text, TODAY) == expected


@pytest.mark.parametrize("text", ["xyz", "1340", "20261340"])
def test_parse_day_rejects_invalid(text):
    with pytest.raises(ServiceError):
        parse_day(text, TODAY)


def test_parse_hhmm():
    assert parse_hhmm("0930") == (9, 30)
    assert parse_hhmm("25:00") == (25, 0)
    with pytest.raises(ServiceError):
        parse_hhmm("30:00")


# ---- service ----
def test_guide_for_resolves_station_by_id_or_name(service: RadirecService):
    assert len(service.guide_for("tbs", "今日")) == 4
    assert len(service.guide_for("TBSラジオ", "今日")) == 4
    with pytest.raises(ServiceError, match="放送局が見つかりません"):
        service.guide_for("XXX")


def test_reserve_at_finds_airing_program(service: RadirecService):
    res, is_new = service.reserve_at("TBS", "今日", "0900")

    assert is_new and res.title.startswith("パンサー向井") and res.station_name == "TBSラジオ"
    with pytest.raises(ServiceError, match="終了"):
        service.reserve_at("TBS", "今日", "0530")
    with pytest.raises(ServiceError, match="見つかりません"):
        service.reserve_at("TBS", "今日", "2300")


def test_reserve_by_start_and_cancel(service: RadirecService):
    res, _ = service.reserve_by_start("TBS", PROGRAMS[3].start.isoformat())

    assert service.cancel(res.id).id == res.id
    with pytest.raises(ServiceError):
        service.cancel(res.id)
    with pytest.raises(ServiceError):
        service.cancel(999)
    with pytest.raises(ServiceError):
        service.reserve_by_start("TBS", datetime(2026, 12, 28, 23, 0, tzinfo=JST).isoformat())


def test_apply_keywords_creates_only_new_reservations(service: RadirecService):
    assert service.apply_keywords() == ()
    service.add_keyword("ふらっと", "TBS")

    created = service.apply_keywords()

    assert len(created) == 2 and all(r.source == SOURCE_KEYWORD for r in created)
    assert service.apply_keywords() == ()
    assert len(service.reservations_on(TODAY)) == 2
    assert len(service.upcoming()) == 2


def test_search_and_keyword_errors(service: RadirecService):
    assert [p.title for p in service.search("スタンバイ")] == ["森本毅郎・スタンバイ！"]
    assert service.search("マイあさ") == ()  # 放送終了済み
    with pytest.raises(ServiceError):
        service.search(" ")
    with pytest.raises(ServiceError):
        service.remove_keyword(42)
    with pytest.raises(ServiceError):
        service.add_keyword("")
    assert service.now() == NOW


def test_recover_marks_interrupted_upload_for_retry(store: Store):
    res, _ = store.add_reservation(PROGRAMS[0], SOURCE_MANUAL)
    store.update_status(res.id, STATUS_RECORDED, file_path="/w/a.m4a")

    store.recover_interrupted(NOW)

    saved = store.get_reservation(res.id)
    assert saved.status == STATUS_RECORDED and saved.error and saved.file_path == "/w/a.m4a"


def test_busy_reservations(store: Store):
    at = datetime(2026, 12, 28, 8, 0, tzinfo=JST)
    lead = timedelta(minutes=31)
    assert store.busy_reservations(at, lead) == ()

    upcoming, _ = store.add_reservation(PROGRAMS[2], SOURCE_MANUAL)  # 8:30 開始
    assert [r.id for r in store.busy_reservations(at, lead)] == [upcoming.id]
    assert store.busy_reservations(at, timedelta(minutes=29)) == ()

    store.update_status(upcoming.id, STATUS_RECORDED, file_path="/w/b.m4a")  # アップロード中
    assert len(store.busy_reservations(at, timedelta(0))) == 1
    store.update_status(upcoming.id, STATUS_RECORDED, file_path="/w/b.m4a", error="network")
    assert store.busy_reservations(at, timedelta(0)) == ()  # 失敗済みは再起動を妨げない
