"""Integration tests against the built read-only SQLite + FTS5 Tamil Bible database."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tamil_bible_mcp.service import TamilBibleService

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "tamil_bible.db"

pytestmark = pytest.mark.skipif(
    not DB_PATH.exists(),
    reason="data/tamil_bible.db not built yet; run tamil-bible-build-db first.",
)


@pytest.fixture(scope="module")
def service() -> TamilBibleService:
    svc = TamilBibleService(DB_PATH)
    yield svc
    svc.close()


def test_stats_match_verified_backup(service: TamilBibleService) -> None:
    stats = service.get_stats()
    assert stats.book_count == 75
    assert stats.total_rows == 38_572
    assert stats.verse_rows == 35_588
    assert stats.heading_rows == 2_984
    assert stats.placeholder_rows_resolved == 185
    by_t = {t.testament: t.book_count for t in stats.testaments}
    assert by_t == {"OT": 39, "DC": 9, "NT": 27}


def test_database_is_strictly_readonly(service: TamilBibleService) -> None:
    with pytest.raises(sqlite3.OperationalError):
        service._conn.execute(
            "INSERT INTO metadata (key, value) VALUES ('tamper', 'nope')"
        )


def test_get_verse_clean_raw_and_formatting(service: TamilBibleService) -> None:
    res = service.get_verse(
        "தொநூ 1:27",
        context_before=1,
        context_after=1,
        include_raw=True,
        include_formatting=True,
    )
    assert res.verse.verse_id == "01001027"
    assert res.verse.raw_text is not None and "␢" in res.verse.raw_text
    assert "␢" not in res.verse.text
    assert res.verse.formatting is not None
    assert res.verse.formatting.has_poetry is True
    assert res.verse.formatting.has_paragraph_break is True
    assert len(res.verse.formatting.poetry_lines) >= 2
    assert res.section_heading == "கடவுள் உலகைப் படைத்தல்"
    assert len(res.context_before) == 1
    assert len(res.context_after) == 1


def test_nfc_fix_present_in_built_db(service: TamilBibleService) -> None:
    res = service.get_verse("19035027")
    assert "விரும்புவோர்" in res.verse.text


def test_merged_placeholder_resolution_and_dedup(service: TamilBibleService) -> None:
    single = service.get_verse("02031005")
    assert single.verse.merged_from == "02031004"
    assert single.verse.text != "Same as above"
    assert len(single.verse.text) > 20

    passage = service.get_passage("Exod 31:4-5", include_headings=False)
    assert passage.count == 1
    assert passage.entries[0].verse_id == "02031004"


def test_sirach_prologue_chapter_zero(service: TamilBibleService) -> None:
    ch = service.get_chapter("Sir", 0, include_headings=True)
    assert ch.chapter == 0
    assert ch.verse_count >= 1
    assert ch.heading_count >= 1


def test_get_chapter_psalm_23(service: TamilBibleService) -> None:
    ch = service.get_chapter("திபா", 23)
    assert ch.book.book_id == 19
    assert ch.verse_count >= 6
    assert any("ஆண்டவரே என் ஆயர்" in e.text for e in ch.entries)


def test_tamil_search_exact_phrase_stem_and_trigram(service: TamilBibleService) -> None:
    # Auto search fuses strategies and finds inflected forms of கடவுள்
    auto_res = service.search("கடவுள்", mode="auto", limit=15)
    assert auto_res.total_returned == 15
    assert "exact" in auto_res.strategies_used
    assert auto_res.has_more is True

    # Phrase search for famous opening verse
    phrase = service.search("தொடக்கத்தில் கடவுள்", mode="phrase", limit=5)
    assert phrase.total_returned >= 1
    assert "01001001" in {h.verse_id for h in phrase.hits}

    # Searching inflected form கடவுளின் should still recall கடவுள் verses via stem/auto
    stem_res = service.search("கடவுளின்", mode="stem", testament="NT", limit=10)
    assert stem_res.total_returned >= 1
    assert all(h.testament == "NT" for h in stem_res.hits)

    # Trigram finds substring / agglutinative root inside compound forms
    tri_res = service.search("அன்பு", mode="trigram", limit=10)
    assert tri_res.total_returned >= 1

    # Placeholder English text must NEVER appear in search results
    placeholder_search = service.search("Same as above", mode="phrase", limit=10)
    assert placeholder_search.total_returned == 0


def test_section_headings_and_random_verse(service: TamilBibleService) -> None:
    headings = service.get_section_headings(book_ref="மத்", query="இயேசு", limit=10)
    assert headings.total_returned >= 1
    assert all(h.row_type == "T" and h.book_id == 49 for h in headings.headings)

    rand = service.get_random_verse(testament="NT")
    assert rand.row_type == "V"
    assert len(rand.text) >= 35


def test_word_index_does_not_split_on_tamil_marks(service: TamilBibleService) -> None:
    def matches(term: str) -> set[int]:
        sql = "SELECT rowid FROM entries_fts_word WHERE entries_fts_word MATCH ?"
        return {row[0] for row in service._conn.execute(sql, (f'"{term}"',))}

    love = matches("அன்பு")
    assert love
    for row_id in love:
        text = service._conn.execute(
            "SELECT search_txt FROM entries WHERE id = ?", (row_id,)
        ).fetchone()[0]
        assert "அன்பு" in text.split()


def test_adjacent_stem_matches_rank_high(service: TamilBibleService) -> None:
    hits = service.search(query="கடவுள் அன்பு", limit=10).hits
    assert "71004008" in {hit.verse_id for hit in hits}
