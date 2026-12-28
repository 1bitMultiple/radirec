"""rclone で Google ドライブへ移動する."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Callable

from radirec.config import UploadConfig

logger = logging.getLogger(__name__)

RCLONE_TIMEOUT_SEC = 3600

Runner = Callable[..., subprocess.CompletedProcess[str]]


class UploadError(Exception):
    """アップロードに失敗."""


def remote_path(remote: str, file_path: Path) -> str:
    return f"{remote.rstrip('/')}/{file_path.name}"


def build_rclone_cmd(rclone: str, src: Path, dest: str) -> list[str]:
    return [rclone, "moveto", str(src), dest, "--retries", "3"]


def upload(config: UploadConfig, file_path: Path, runner: Runner = subprocess.run) -> str:
    dest = remote_path(config.remote, file_path)
    try:
        result = runner(
            build_rclone_cmd(config.rclone, file_path, dest),
            capture_output=True, text=True, timeout=RCLONE_TIMEOUT_SEC,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UploadError(f"rclone を実行できません: {exc}") from exc
    if result.returncode != 0:
        raise UploadError(f"rclone 失敗 ({result.returncode}): {result.stderr.strip()[-500:]}")
    logger.info("アップロード完了: %s", dest)
    return dest
