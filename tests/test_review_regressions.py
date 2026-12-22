"""Regressions for bugs found in code review."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from tamil_bible_mcp.config import Settings
from tamil_bible_mcp.server import create_http_app
from tamil_bible_mcp.service import TamilBibleService

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "tamil_bible.db"
pytestmark = pytest.mark.skipif(not DB_PATH.exists(), reason="database not built")


@pytest.fixture(scope="module")
def service() -> Iterator[TamilBibleService]:
    svc = TamilBibleService(DB_PATH)
    yield svc
    svc.close()


def _statuses(api_key: str, headers: list[dict[str, str | bytes]]) -> list[int]:
    cfg = Settings(mcp_allowed_hosts="testserver", mcp_api_key=api_key, mcp_rate_limit_requests=3)
    with TestClient(create_http_app(cfg)) as client:
        return [client.post("/mcp", headers=h).status_code for h in headers]


def test_forged_forwarded_for_cannot_dodge_rate_limit() -> None:
    headers = [{"authorization": "Bearer x", "x-forwarded-for": f"1.1.1.{i}"} for i in range(5)]
    assert _statuses("key", headers)[-1] == 429


def test_rotating_tokens_cannot_dodge_rate_limit_without_api_key() -> None:
    assert _statuses("", [{"authorization": f"Bearer t{i}"} for i in range(5)])[-1] == 429


def test_non_ascii_token_is_unauthorized() -> None:
    assert _statuses("key", [{"authorization": b"Bearer \xe9"}]) == [401]


@pytest.mark.parametrize("book", ["Jude", "Obad", "Phlm", "2 John", "3 John"])
def test_single_chapter_book_number_is_a_verse(service: TamilBibleService, book: str) -> None:
    res = service.resolve_reference(f"{book} 5")
    assert (res.chapter, res.verse_start, res.verse_end) == (1, 5, 5)


def test_heading_introduces_the_following_verse(service: TamilBibleService) -> None:
    assert service.get_verse("Matt 5:12").section_heading == "பேறுபெற்றோர்"
    assert service.get_verse("Matt 5:13").section_heading == "உப்பும் ஒளியும்"
    entries = service.get_passage("Matt 5:13-14").entries
    assert [(e.row_type, e.reference_en) for e in entries] == [
        ("T", "Matt 5:13"),
        ("V", "Matt 5:13"),
        ("V", "Matt 5:14"),
    ]
    assert service.get_passage("Matt 5:3-12").entries[-1].row_type == "V"


def test_merged_verses_are_not_repeated(service: TamilBibleService) -> None:
    verses = [e for e in service.get_passage("44000002").entries if e.row_type == "V"]
    assert len(verses) == 1
    merged = service.get_passage("Sir 0:2-14").entries
    assert len([e for e in merged if e.row_type == "V"]) == 1
    assert service.get_verse("Sir 0:2", context_before=2).context_before == []


@pytest.mark.parametrize("query", ["கடவுள்", "இயேசு"])
def test_search_pages_do_not_overlap(service: TamilBibleService, query: str) -> None:
    ids = [
        (hit.verse_id, hit.row_type)
        for offset in range(0, 150, 10)
        for hit in service.search(query, offset=offset, limit=10).hits
    ]
    assert len(ids) == len(set(ids))


def test_lower_case_log_level_is_accepted() -> None:
    assert Settings(log_level="info").log_level == "INFO"
