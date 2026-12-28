"""Slack への投稿（未設定ならログ出力のみ）."""

from __future__ import annotations

import logging
from typing import Any, Protocol

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from radirec.config import SlackConfig

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    def post(self, text: str, blocks: list[dict[str, Any]] | None = None) -> None: ...


class LogNotifier:
    def post(self, text: str, blocks: list[dict[str, Any]] | None = None) -> None:
        logger.info("[notify] %s", text)


class SlackNotifier:
    def __init__(self, config: SlackConfig, client: WebClient | None = None) -> None:
        self._channel = config.channel
        self._client = client or WebClient(token=config.bot_token)

    def post(self, text: str, blocks: list[dict[str, Any]] | None = None) -> None:
        try:
            self._client.chat_postMessage(channel=self._channel, text=text, blocks=blocks)
        except SlackApiError as exc:
            logger.error("Slack 投稿に失敗: %s (%s)", exc.response.get("error"), text[:100])


def create_notifier(config: SlackConfig) -> Notifier:
    return SlackNotifier(config) if config.can_post else LogNotifier()
