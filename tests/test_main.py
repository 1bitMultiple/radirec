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
    assert cli.cmd_guide(app, Namespace(station="TBS", day="今日")) == 0
    assert cli.cmd_search(app, Namespace(word="ふらっと", station=None)) == 0
    assert cli.cmd_reserve(app, Namespace(station="TBS", day="今日", time="0900")) == 0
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

    assert cli.cmd_record(app, Namespace(station="TBS", minutes=1, no_upload=True)) == 0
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
