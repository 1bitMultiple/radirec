from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import requests

from radirec.config import parse_config
from radirec.guide import GuideClient
from radirec.models import JST
from radirec.service import RadirecService
from radirec.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
GUIDE_XML = (FIXTURES / "guide_20261228.xml").read_bytes()
GUIDE_XML_JP27 = (FIXTURES / "guide_20261228_JP27.xml").read_bytes()
NOW = datetime(2026, 12, 28, 7, 0, tzinfo=JST)


@dataclass
class FakeResponse:
    status_code: int = 200
    content: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    json_body: dict[str, Any] | None = None

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> dict[str, Any]:
        return self.json_body or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    """URL に含まれる文字列で応答を切り替えるセッション."""

    def __init__(self, routes: dict[str, FakeResponse] | None = None) -> None:
        # 先に登録したキーが優先（エリア別の番組表を既定の番組表より先に照合する）
        self.routes = {
            "/v3/program/date/20261228/JP27.xml": FakeResponse(content=GUIDE_XML_JP27),
            **(routes or {}),
        }
        self.routes.setdefault("/v3/program/date/20261228/", FakeResponse(content=GUIDE_XML))
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def _match(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((method, url, kwargs))
        for key, res in self.routes.items():
            if key in url:
                return res
        return FakeResponse(status_code=404)

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._match("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._match("POST", url, **kwargs)


class RecordingNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def post(self, text: str, blocks: list[dict[str, Any]] | None = None) -> None:
        self.messages.append(text)


def completed(returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


@pytest.fixture
def fake_session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def store() -> Store:
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture
def guide(fake_session: FakeSession) -> GuideClient:
    return GuideClient("JP13", fake_session)  # type: ignore[arg-type]


@pytest.fixture
def service(store: Store, guide: GuideClient) -> RadirecService:
    return RadirecService(store, guide, guide_days=2, now_fn=lambda: NOW)


@pytest.fixture
def premium_service(store: Store, guide: GuideClient) -> RadirecService:
    return RadirecService(store, guide, guide_days=2, now_fn=lambda: NOW, areafree=True)


@pytest.fixture
def config(tmp_path: Path):
    return parse_config({
        "recording": {"work_dir": str(tmp_path / "work"), "max_retries": 2},
        "storage": {"db_path": str(tmp_path / "db.sqlite")},
        "upload": {"remote": "gdrive:/radiko/test"},
    })
