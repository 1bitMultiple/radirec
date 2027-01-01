from argparse import Namespace
from pathlib import Path

import pytest

from radirec import main as cli
from radirec.config import load_config
from radirec.pipeline import PipelineResult

from conftest import NOW


class FakePipeline:
    def __init__(self) -> None:
        self.config = None

    def with_config(self, config):
        self.config = config
        return self

    def run(self, res):
        return PipelineResult(True, f"done {res.station_id}")


@pytest.fixture
def app(config, service):
    return cli.App(config, service, FakePipeline())  # type: ignore[arg-type]


def test_main_reports_missing_config(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("RADIREC_CONFIG", raising=False)

    assert cli.main(["list"]) == 1
    assert "設定ファイルが見つかりません" in capsys.readouterr().err


def test_main_requires_keyword_value(capsys):
    assert cli.main(["keyword", "add"]) == 2


def test_load_config_from_file_and_build_app(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(f'[storage]\ndb_path = "{tmp_path / "db.sqlite"}"\n[radiko]\narea = "JP27"\n')
    path.chmod(0o600)

    config = load_config(str(path))
    app = cli.build_app(config)

    assert config.radiko.area == "JP27"
    assert app.service.keywords() == ()
    app.service.store.close()


def test_load_config_reports_toml_error(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text("[radiko\n")
    with pytest.raises(cli.ConfigError, match="TOML"):
        load_config(str(path))


def test_cli_commands(app, capsys):
    assert cli.cmd_guide(app, Namespace(station="TBS", day="今日", area=None)) == 0
    assert cli.cmd_search(app, Namespace(word="ふらっと", station=None, area=None)) == 0
    assert cli.cmd_reserve(app, Namespace(station="TBS", day="今日", time="0900", area=None)) == 0
    assert cli.cmd_list(app, Namespace()) == 0
    out = capsys.readouterr().out
    assert "パンサー向井" in out and "予約しました" in out

    res_id = app.service.upcoming()[0].id
    assert cli.cmd_cancel(app, Namespace(id=res_id)) == 0
    assert cli.cmd_keyword(app, Namespace(action="add", value="スタンバイ", station=None)) == 0
    assert cli.cmd_keyword(app, Namespace(action="list", value=None, station=None)) == 0
    keyword_id = app.service.keywords()[0].id
    assert cli.cmd_keyword(app, Namespace(action="del", value=str(keyword_id), station=None)) == 0
    out = capsys.readouterr().out
    assert "自動予約" in out and "削除" in out


def test_cmd_record_uses_current_program_and_disables_upload(app, capsys, monkeypatch):
    monkeypatch.setattr(app.service, "now", lambda: NOW.replace(hour=9))

    assert cli.cmd_record(app, Namespace(station="TBS", minutes=1, no_upload=True, area=None)) == 0
    assert app.pipeline.config.upload.enabled is False
    res = app.service.store.list_reservations(("scheduled",))[0]
    assert res.title.startswith("パンサー向井")


def test_cmd_notify_prints_message(app, capsys):
    assert cli.cmd_notify(app, Namespace()) == 0
    assert "明日" in capsys.readouterr().out


def test_idle_check_blocks_when_recording_is_near(app, capsys, monkeypatch):
    notified = []
    monkeypatch.setattr(cli, "create_notifier", lambda cfg: type("N", (), {"post": lambda self, t, blocks=None: notified.append(t)})())
    args = Namespace(window_min=30, notify=True)

    assert cli.cmd_idle_check(app, args) == 0
    assert notified and "再起動" in notified[0]

    app.service.reserve_at("TBS", "今日", "0900")
    monkeypatch.setattr(app.service, "now", lambda: NOW.replace(hour=8, minute=10))
    assert cli.cmd_idle_check(app, args) == 1
    assert "再起動できません" in capsys.readouterr().out
    assert len(notified) == 1


def test_cli_area_options(config, premium_service, capsys):
    app = cli.App(config, premium_service, FakePipeline())  # type: ignore[arg-type]

    assert cli.cmd_guide(app, Namespace(station="ABC", day="今日", area="大阪")) == 0
    assert cli.cmd_search(app, Namespace(word="ふらっと", station=None, area="JP27")) == 0
    assert cli.cmd_reserve(app, Namespace(station="ABC", day="今日", time="1000", area="JP27")) == 0
    assert cli.cmd_stations(app, Namespace(area="JP27")) == 0
    assert cli.cmd_areas(app, Namespace()) == 0
    out = capsys.readouterr().out
    assert "おはようパーソナリティ" in out and "予約しました" in out
    assert "ABC\tABCラジオ" in out and "JP27\t大阪" in out


def test_cli_parser_accepts_area_option():
    parser = cli.build_parser()
    assert parser.parse_args(["guide", "ABC", "明日", "--area", "JP27"]).area == "JP27"
    assert parser.parse_args(["search", "伊集院", "-a", "大阪"]).area == "大阪"
    assert parser.parse_args(["reserve", "ABC", "明日", "2500", "--area", "JP27"]).area == "JP27"
    assert parser.parse_args(["stations"]).area is None
    assert parser.parse_args(["areas"]).func is cli.cmd_areas


def test_build_app_enables_areafree_only_with_premium(tmp_path: Path):
    def service_for(radiko: dict[str, str]):
        from radirec.config import parse_config
        config = parse_config({"radiko": radiko, "storage": {"db_path": str(tmp_path / "a.db")}})
        return cli.build_app(config).service

    assert service_for({"mail": "a@example.com", "password": "x"}).resolve_area("JP27") == "JP27"
    from radirec.service import ServiceError
    with pytest.raises(ServiceError, match="プレミアム"):
        service_for({}).resolve_area("JP27")


def test_cmd_record_uses_program_of_given_area(config, premium_service, monkeypatch):
    app = cli.App(config, premium_service, FakePipeline())  # type: ignore[arg-type]
    monkeypatch.setattr(app.service, "now", lambda: NOW.replace(hour=10))

    assert cli.cmd_record(app, Namespace(station="ABC", minutes=1, no_upload=True, area="大阪")) == 0

    res = app.service.store.list_reservations(("scheduled",))[0]
    assert res.title == "大阪ふらっとラジオ" and res.station_name == "ABCラジオ"


def test_cmd_record_without_area_falls_back_to_manual_title(config, premium_service, monkeypatch):
    app = cli.App(config, premium_service, FakePipeline())  # type: ignore[arg-type]
    monkeypatch.setattr(app.service, "now", lambda: NOW.replace(hour=10))

    assert cli.cmd_record(app, Namespace(station="ABC", minutes=1, no_upload=True, area=None)) == 0

    res = app.service.store.list_reservations(("scheduled",))[0]
    assert res.title == "ABC 手動録音"


def test_cmd_record_other_area_requires_premium(app):
    from radirec.service import ServiceError
    with pytest.raises(ServiceError, match="プレミアム"):
        cli.cmd_record(app, Namespace(station="ABC", minutes=1, no_upload=True, area="JP27"))
    assert app.service.store.list_reservations(("scheduled",)) == ()


def test_record_parser_accepts_area_option():
    args = cli.build_parser().parse_args(["record", "ABC", "1", "--no-upload", "-a", "JP27"])
    assert (args.station, args.minutes, args.no_upload, args.area) == ("ABC", 1, True, "JP27")
