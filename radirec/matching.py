"""キーワードと番組の照合（純粋関数）."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable

from radirec.models import Keyword, Program


def _normalize(text: str) -> str:
    return text.casefold()


def program_contains(program: Program, word: str) -> bool:
    """タイトル・出演者・タグのいずれかに word を含むか（大文字小文字無視）."""
    needle = _normalize(word.strip())
    if not needle:
        return False
    haystacks = (program.title, program.performer, *program.tags)
    return any(needle in _normalize(h) for h in haystacks)


def keyword_matches(program: Program, keyword: Keyword) -> bool:
    if keyword.station_id and keyword.station_id != program.station_id:
        return False
    return program_contains(program, keyword.word)


def find_matches(
    programs: Iterable[Program],
    keywords: Iterable[Keyword],
    now: datetime,
) -> tuple[tuple[Program, Keyword], ...]:
    """未終了の番組のうちキーワードに一致するもの（番組ごとに最初の一致のみ）."""
    keyword_list = tuple(keywords)
    matches: list[tuple[Program, Keyword]] = []
    for program in programs:
        if program.end <= now:
            continue
        hit = next((k for k in keyword_list if keyword_matches(program, k)), None)
        if hit is not None:
            matches.append((program, hit))
    return tuple(matches)


def search(
    programs: Iterable[Program],
    word: str,
    now: datetime,
    station_id: str = "",
) -> tuple[Program, ...]:
    return tuple(sorted(
        (
            p for p in programs
            if p.end > now
            and (not station_id or p.station_id == station_id)
            and program_contains(p, word)
        ),
        key=lambda p: p.start,
    ))
