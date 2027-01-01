from datetime import date, datetime

import pytest

from radirec.areas import AREAS, area_name, is_area_token, resolve_area
from radirec.formatting import parse_reserve_value, reserve_value
from radirec.guide import GuideClient
from radirec.models import JST
from radirec.service import RadirecService, ServiceError
from radirec.slack_bot import handle_command, handle_reserve_action

from conftest import FakeSession


# ---- areas ----
def test_areas_cover_all_prefectures():
    assert len(AREAS) == 47
    assert AREAS["JP1"] == "北海道" and AREAS["JP13"] == "東京" and AREAS["JP47"] == "沖縄"


@pytest.mark.parametrize("text, expected", [
    ("JP27", "JP27"), ("jp27", "JP27"), ("大阪", "JP27"), ("大阪府", "JP27"),
    ("東京都", "JP13"), ("北海道", "JP1"), ("京都府", "JP26"), ("神奈川県", "JP14"),
])
def test_resolve_area(text, expected):
    assert resolve_area(text) == expected
    assert is_area_token(text)


@pytest.mark.parametrize("text", ["JP0", "JP48", "TBS", "明日", "", "大阪市"])
def test_resolve_area_rejects_unknown(text):
    assert not is_area_token(text)
    with pytest.raises(ValueError, match="エリア"):
        resolve_area(text)


def test_area_name():
    assert area_name("JP27") == "大阪"
    assert area_name("JP99") == "JP99"


# ---- guide client ----
def test_guide_client_caches_per_area(fake_session: FakeSession):
    client = GuideClient("JP13", fake_session)  # type: ignore[arg-type]
    day = date(2026, 12, 28)

    osaka = client.fetch_day(day, area="JP27")
    tokyo = client.fetch_day(day)
    client.fetch_day(day, area="JP27")

    assert [p.station_id for p in osaka] == ["ABC", "ABC"]
    assert {p.station_id for p in tokyo} == {"TBS", "JOAK"}
    assert len([c for c in fake_session.calls if "JP27" in c[1]]) == 1
    assert client.stations(day, area="JP27") == (("ABC", "ABCラジオ"),)
    found = client.find_at("ABC", datetime(2026, 12, 28, 10, 0, tzinfo=JST), area="JP27")
    assert found is not None and found.title == "大阪ふらっとラジオ"
    assert client.area == "JP13"


# ---- service ----
def test_other_area_requires_premium(service: RadirecService):
    with pytest.raises(ServiceError, match="プレミアム"):
        service.guide_for("ABC", "今日", "JP27")
    with pytest.raises(ServiceError, match="プレミアム"):
        service.stations("大阪")
    # 既定エリアはプレミアムなしでも指定できる
    assert len(service.guide_for("TBS", "今日", "JP13")) == 4


def test_premium_service_uses_other_area(premium_service: RadirecService):
    assert len(premium_service.guide_for("ABC", "今日", "大阪")) == 2
    assert premium_service.stations("JP27") == (("ABC", "ABCラジオ"),)
    assert [p.title for p in premium_service.search("ふらっと", "", "JP27")] == ["大阪ふらっとラジオ"]

    res, is_new = premium_service.reserve_at("ABC", "今日", "1000", "JP27")
    assert is_new and res.station_id == "ABC" and res.station_name == "ABCラジオ"

    start = datetime(2026, 12, 28, 9, 0, tzinfo=JST).isoformat()
    _, again = premium_service.reserve_by_start("ABC", start, "JP27")
    assert not again
    with pytest.raises(ServiceError, match="エリア"):
        premium_service.guide_for("ABC", "今日", "JP99")
    with pytest.raises(ServiceError, match="放送局が見つかりません"):
        premium_service.guide_for("ABC", "今日")  # 既定エリアには ABC はない


# ---- slack ----
def test_slack_guide_with_area_puts_area_in_button(premium_service: RadirecService):
    replies = handle_command(premium_service, "guide ABC 今日 JP27")

    assert "大阪" in replies[0].text
    values = [b["accessory"]["value"] for b in replies[0].blocks if "accessory" in b]
    assert values and all(parse_reserve_value(v)[2] == "JP27" for v in values)
    assert "予約しました" in handle_reserve_action(premium_service, values[-1]).text


def test_slack_area_argument_for_each_command(premium_service: RadirecService):
    assert "大阪ふらっとラジオ" in str(handle_command(premium_service, "guide ABC 大阪")[0].blocks)
    assert "`ABC`" in handle_command(premium_service, "stations JP27")[0].text
    assert "検索結果 1 件" in handle_command(premium_service, "search ふらっと JP27")[0].text
    assert "検索結果 1 件" in handle_command(premium_service, "search ふらっと ABC JP27")[0].text
    assert "予約しました" in handle_command(premium_service, "rec ABC 今日 0930 JP27")[0].text
    # 必須の引数しかないときはエリアとして扱わない（「大阪」で検索できる）
    assert "検索結果" in handle_command(premium_service, "search 大阪")[0].text


def test_slack_area_without_premium_warns(service: RadirecService):
    text = handle_command(service, "guide ABC 今日 JP27")[0].text
    assert ":warning:" in text and "プレミアム" in text


def test_slack_areas_command(service: RadirecService):
    text = handle_command(service, "areas")[0].text
    assert "`JP27` 大阪" in text and "`JP13` 東京" in text


def test_reserve_value_is_backward_compatible():
    assert parse_reserve_value('{"s": "TBS", "t": "2026-12-28T09:00:00+09:00"}') == (
        "TBS", "2026-12-28T09:00:00+09:00", "",
    )
