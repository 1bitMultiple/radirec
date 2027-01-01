from datetime import datetime, timedelta
from pathlib import Path

import logging

import pytest

from radirec.config import NhkConfig, RadikoConfig, RecordingConfig
from radirec.models import JST
from radirec.recorder import (
    NhkClient,
    RadikoClient,
    Recorder,
    RecordError,
    StreamSource,
    build_ffmpeg_cmd,
    parse_nhk_stream_url,
    partial_key,
    select_radiko_stream,
)

from conftest import FakeResponse, FakeSession, completed

STREAM_XML = b"""<?xml version="1.0"?><urls>
<url areafree="0"><playlist_create_url>https://a.example/live.m3u8?type=b</playlist_create_url></url>
<url areafree="0"><playlist_create_url>https://radiko.jp/v2/api/playlist_create/TBS</playlist_create_url></url>
<url areafree="1"><playlist_create_url>https://a.example/live.m3u8?type=c</playlist_create_url></url>
</urls>"""

NHK_XML = b"""<?xml version="1.0"?><radiru_config><stream_url>
<data><area>sapporo</area><r1hls><![CDATA[https://n.example/6.m3u8]]></r1hls></data>
<data><area>tokyo</area><r1hls><![CDATA[https://n.example/3.m3u8]]></r1hls>
<fmhls><![CDATA[https://n.example/5.m3u8]]></fmhls></data>
</stream_url></radiru_config>"""

AUTH1 = FakeResponse(headers={
    "X-Radiko-AuthToken": "TOKEN", "X-Radiko-KeyOffset": "8", "X-Radiko-KeyLength": "16",
})


def radiko_session(**extra: FakeResponse) -> FakeSession:
    return FakeSession({
        "/v2/api/auth1": AUTH1,
        "/v2/api/auth2": FakeResponse(content=b"JP13,tokyo"),
        "stream_smh_multi": FakeResponse(content=STREAM_XML),
        "config_web.xml": FakeResponse(content=NHK_XML),
        **extra,
    })


def test_partial_key_matches_known_value():
    # radi.sh と同じ: 固定キーの offset=8,len=16 を base64
    assert partial_key(8, 16) == "M2MwM2IzNTJlMWVmMmZkNg=="


def test_select_radiko_stream_by_areafree():
    assert select_radiko_stream(STREAM_XML, False).endswith("type=b")
    assert select_radiko_stream(STREAM_XML, True).endswith("type=c")
    with pytest.raises(RecordError):
        select_radiko_stream(b"<urls/>", False)


def test_parse_nhk_stream_url_by_area():
    assert parse_nhk_stream_url(NHK_XML, "tokyo", "fmhls") == "https://n.example/5.m3u8"
    with pytest.raises(RecordError):
        parse_nhk_stream_url(NHK_XML, "sapporo", "fmhls")


def test_build_ffmpeg_cmd_includes_headers_and_duration(tmp_path: Path):
    cmd = build_ffmpeg_cmd("ffmpeg", StreamSource("u", (("X-Radiko-AuthToken", "T"),)), 90, tmp_path / "o.m4a")

    assert cmd[cmd.index("-headers") + 1] == "X-Radiko-AuthToken: T\r\n"
    assert cmd[cmd.index("-t") + 1] == "90"
    assert "-headers" not in build_ffmpeg_cmd("ffmpeg", StreamSource("u"), 1, tmp_path / "o")
    assert "-http_persistent" not in cmd  # radiko には付けない


def test_radiko_stream_source_without_premium():
    session = radiko_session()
    with RadikoClient(RadikoConfig(), session).open_stream("TBS") as source:  # type: ignore[arg-type]
        pass

    assert source.url.endswith("type=b")
    assert source.headers == (("X-Radiko-AuthToken", "TOKEN"),)
    auth2 = next(c for c in session.calls if "auth2" in c[1])
    assert auth2[2]["headers"]["X-Radiko-PartialKey"] == partial_key(8, 16)
    assert not any("login" in c[1] for c in session.calls)


def test_radiko_premium_login_passes_session_and_logs_out():
    session = radiko_session(**{"member/login": FakeResponse(
        content=b"{}", json_body={"radiko_session": "SESS", "areafree": "1"})})
    config = RadikoConfig(mail="m@example.com", password="pw")

    with RadikoClient(config, session).open_stream("TBS") as source:  # type: ignore[arg-type]
        # エリアフリーの権限はログイン中だけ有効なので、録音中はログアウトしない
        assert not any("logout" in c[1] for c in session.calls)

    assert source.url.endswith("type=c")
    auth2 = next(c for c in session.calls if "auth2" in c[1])
    assert auth2[2]["params"] == {"radiko_session": "SESS"}
    logout = [c for c in session.calls if "logout" in c[1]]
    assert len(logout) == 1 and logout[0][2]["data"] == {"radiko_session": "SESS"}


def test_radiko_premium_logs_out_even_when_stream_lookup_fails():
    session = radiko_session(**{
        "member/login": FakeResponse(content=b"{}", json_body={"radiko_session": "SESS", "areafree": "1"}),
        "stream_smh_multi": FakeResponse(status_code=500),
    })
    config = RadikoConfig(mail="m@example.com", password="pw")

    with pytest.raises(Exception):
        with RadikoClient(config, session).open_stream("ABC"):  # type: ignore[arg-type]
            pass

    assert any("logout" in c[1] for c in session.calls)


def test_radiko_auth2_area_is_decoded_as_utf8(caplog):
    class Latin1Response(FakeResponse):
        @property
        def text(self) -> str:  # requests は charset がないと ISO-8859-1 で読む
            return self.content.decode("latin-1")

    session = radiko_session(**{"/v2/api/auth2": Latin1Response(content="JP13,東京都,tokyo Japan".encode())})
    with caplog.at_level(logging.INFO, logger="radirec.recorder"):
        RadikoClient(RadikoConfig(), session).authorize()  # type: ignore[arg-type]

    assert "JP13,東京都,tokyo Japan" in caplog.text


def test_radiko_premium_login_failure_raises():
    session = radiko_session(**{"member/login": FakeResponse(
        status_code=401, content=b"{}", json_body={"error_message": "NG"})})
    with pytest.raises(RecordError, match="NG"):
        with RadikoClient(RadikoConfig(mail="m", password="p"), session).open_stream("TBS"):  # type: ignore[arg-type]
            pass


def test_radiko_auth_failure_raises():
    session = radiko_session(**{"/v2/api/auth1": FakeResponse(status_code=400)})
    with pytest.raises(RecordError, match="auth1"):
        RadikoClient(RadikoConfig(), session).authorize()  # type: ignore[arg-type]


def test_nhk_rejects_unknown_station():
    with pytest.raises(RecordError):
        with NhkClient(NhkConfig(), radiko_session()).open_stream("TBS"):  # type: ignore[arg-type]
            pass


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def make_recorder(tmp_path: Path, runner, clock: Clock) -> Recorder:
    session = radiko_session()
    return Recorder(
        RecordingConfig(work_dir=tmp_path, max_retries=2),
        RadikoClient(RadikoConfig(), session),  # type: ignore[arg-type]
        NhkClient(NhkConfig(), session),  # type: ignore[arg-type]
        runner=runner, now_fn=clock, sleep_fn=clock.advance,
    )


def test_record_single_part_uses_nhk_for_joak(tmp_path: Path):
    clock = Clock(datetime(2026, 12, 28, 9, 0, tzinfo=JST))
    calls = []

    def runner(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[-1]).write_bytes(b"audio")
        clock.advance(int(cmd[cmd.index("-t") + 1]))
        return completed()

    out = make_recorder(tmp_path, runner, clock).record("JOAK", clock.now + timedelta(minutes=10), tmp_path / "a.m4a")

    assert out.read_bytes() == b"audio"
    assert calls[0][calls[0].index("-i") + 1] == "https://n.example/3.m3u8"
    assert calls[0][calls[0].index("-http_persistent") + 1] == "0"
    assert calls[0].index("-http_persistent") < calls[0].index("-i")
    assert calls[0][calls[0].index("-t") + 1] == "600"


def test_record_reconnects_and_concats_when_stream_drops(tmp_path: Path):
    clock = Clock(datetime(2026, 12, 28, 9, 0, tzinfo=JST))
    calls = []

    def runner(cmd, **kwargs):
        calls.append(cmd)
        if "concat" in cmd:
            Path(cmd[-1]).write_bytes(b"joined")
            return completed()
        Path(cmd[-1]).write_bytes(b"x")
        clock.advance(120 if len(calls) == 1 else int(cmd[cmd.index("-t") + 1]))
        return completed(1 if len(calls) == 1 else 0, "dropped")

    out = make_recorder(tmp_path, runner, clock).record("TBS", clock.now + timedelta(minutes=10), tmp_path / "b.m4a")

    assert out.read_bytes() == b"joined"
    assert [c[c.index("-t") + 1] for c in calls if "concat" not in c] == ["600", "475"]
    assert not list(tmp_path.glob("*.part*"))


def test_record_raises_when_nothing_recorded(tmp_path: Path):
    clock = Clock(datetime(2026, 12, 28, 9, 0, tzinfo=JST))

    def runner(cmd, **kwargs):
        clock.advance(10)
        return completed(1, "403 Forbidden")

    with pytest.raises(RecordError, match="403"):
        make_recorder(tmp_path, runner, clock).record("TBS", clock.now + timedelta(minutes=10), tmp_path / "c.m4a")


def test_record_reports_ffmpeg_output_when_file_is_empty(tmp_path: Path):
    clock = Clock(datetime(2026, 12, 28, 9, 0, tzinfo=JST))

    def runner(cmd, **kwargs):
        clock.advance(int(cmd[cmd.index("-t") + 1]))
        return completed(0, "Unable to open key file")

    with pytest.raises(RecordError, match="音声が保存されていません: Unable to open key file"):
        make_recorder(tmp_path, runner, clock).record("JOAK", clock.now + timedelta(minutes=2), tmp_path / "d.m4a")


@pytest.mark.parametrize("returncode", [0, 1])
def test_record_logs_out_of_premium_only_after_ffmpeg_finishes(tmp_path: Path, returncode: int):
    clock = Clock(datetime(2026, 12, 28, 9, 0, tzinfo=JST))
    session = radiko_session(**{"member/login": FakeResponse(
        content=b"{}", json_body={"radiko_session": "SESS", "areafree": "1"})})
    logged_out_during_ffmpeg = []

    def runner(cmd, **kwargs):
        logged_out_during_ffmpeg.append(any("logout" in c[1] for c in session.calls))
        Path(cmd[-1]).write_bytes(b"audio")
        clock.advance(int(cmd[cmd.index("-t") + 1]))
        return completed(returncode, "" if returncode == 0 else "dropped")

    recorder = Recorder(
        RecordingConfig(work_dir=tmp_path, max_retries=0),
        RadikoClient(RadikoConfig(mail="m@example.com", password="pw"), session),  # type: ignore[arg-type]
        NhkClient(NhkConfig(), session),  # type: ignore[arg-type]
        runner=runner, now_fn=clock, sleep_fn=clock.advance,
    )
    recorder.record("ABC", clock.now + timedelta(minutes=2), tmp_path / "e.m4a")

    assert logged_out_during_ffmpeg == [False]
    assert len([c for c in session.calls if "logout" in c[1]]) == 1
