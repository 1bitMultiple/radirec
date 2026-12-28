from datetime import date, datetime, timedelta

import pytest

from radirec.guide import GuideClient, GuideError, broadcast_day, clean_text, parse_guide_xml
from radirec.matching import find_matches, program_contains, search
from radirec.models import JST, Keyword

from conftest import GUIDE_XML, NOW, FakeSession


def test_parse_guide_xml_reads_programs_with_metadata():
    programs = parse_guide_xml(GUIDE_XML)

    assert len(programs) == 8
    first = programs[0]
    assert first.station_id == "TBS"
    assert first.station_name == "TBSラジオ"
    assert first.title == "大島由香里 BRAND-NEW MORNING"
    assert first.start == datetime(2026, 12, 28, 5, 0, tzinfo=JST)
    assert first.duration == timedelta(minutes=90)
    assert first.image_url.startswith("https://")
    assert "健康" in first.tags
    assert "<br" not in first.description and "&lt;" not in first.description


def test_parse_guide_xml_raises_on_broken_xml():
    with pytest.raises(GuideError):
        parse_guide_xml(b"<radiko><broken>")


def test_clean_text_strips_html_and_entities():
    assert clean_text("a&lt;br&gt;b <u>c</u>&amp;d") == "a\nb c&d"
    assert clean_text(None) == ""


def test_broadcast_day_switches_at_5am():
    assert broadcast_day(datetime(2026, 12, 29, 4, 59, tzinfo=JST)) == date(2026, 12, 28)
    assert broadcast_day(datetime(2026, 12, 29, 5, 0, tzinfo=JST)) == date(2026, 12, 29)


def test_guide_client_caches_and_tolerates_missing_days(fake_session: FakeSession):
    client = GuideClient("JP13", fake_session)  # type: ignore[arg-type]

    programs = client.fetch_days(date(2026, 12, 28), 2)
    client.fetch_day(date(2026, 12, 28))

    assert len(programs) == 8  # 12/29 は 404 だが例外にならない
    guide_calls = [c for c in fake_session.calls if "20261228" in c[1]]
    assert len(guide_calls) == 1


def test_guide_client_raises_on_http_error(fake_session: FakeSession):
    client = GuideClient("JP13", fake_session)  # type: ignore[arg-type]
    with pytest.raises(GuideError):
        client.fetch_day(date(2027, 1, 5))


def test_find_at_and_stations(guide: GuideClient):
    program = guide.find_at("TBS", datetime(2026, 12, 28, 9, 0, tzinfo=JST))

    assert program is not None and program.title.startswith("パンサー向井")
    assert guide.find_at("TBS", datetime(2026, 12, 28, 23, 0, tzinfo=JST)) is None
    assert [sid for sid, _ in guide.stations(date(2026, 12, 28))] == ["TBS", "JOAK"]


def test_program_contains_matches_title_performer_and_tags_case_insensitive():
    program = parse_guide_xml(GUIDE_XML)[0]

    assert program_contains(program, "brand-new")
    assert program_contains(program, "西川")
    assert program_contains(program, "朝のニュース")
    assert not program_contains(program, "存在しない語")
    assert not program_contains(program, "  ")


def test_find_matches_skips_finished_and_respects_station_filter():
    programs = parse_guide_xml(GUIDE_XML)
    keywords = (Keyword(1, "朝のニュース", ""), Keyword(2, "マイあさ", "TBS"))

    matches = find_matches(programs, keywords, NOW)

    titles = [p.title for p, _ in matches]
    assert titles == ["森本毅郎・スタンバイ！"]  # BRAND-NEW MORNING は終了済み、マイあさは局違い


def test_search_filters_by_station_and_sorts():
    programs = parse_guide_xml(GUIDE_XML)

    result = search(programs, "ふらっと", NOW, "TBS")

    assert [p.start.hour for p in result] == [8, 10]
    assert search(programs, "ふらっと", NOW, "JOAK") == ()
