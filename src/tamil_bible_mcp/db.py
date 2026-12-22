"""Read-only SQLite connection helper with strict immutability and query safety."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import quote

from tamil_bible_mcp.models import (
    BibleEntry,
    BookInfo,
    FormattingInfo,
    RowType,
    Testament,
)

# For heading rows: the first verse after the heading's position (NULL at a chapter's end).
NEXT_VERSE_SQL = """(
    SELECT MIN(n.verse) FROM entries n
    WHERE e.row_type = 'T' AND n.book_id = e.book_id AND n.chapter = e.chapter
      AND n.row_type = 'V' AND (n.verse > e.verse OR e.verse = 0)
)"""


def heading_reference(abbr: str, chapter: int, next_verse: int | None) -> str:
    return f"{abbr} {chapter}" if next_verse is None else f"{abbr} {chapter}:{next_verse}"


def open_readonly_db(db_path: Path) -> sqlite3.Connection:
    """Open the SQLite database strictly read-only with FTS5 and safe pragmas."""
    resolved = db_path.expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(
            f"SQLite database not found at {resolved}. "
            "Run `tamil-bible-build-db` to build it from the SQL backup."
        )
    # RFC 3986 path quoting for URI mode (handles spaces cleanly)
    uri = f"file:{quote(str(resolved))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA cache_size = -16000")  # ~16 MiB read cache
    conn.execute("PRAGMA mmap_size = 67108864")  # 64 MiB mmap for instant reads
    conn.execute("PRAGMA temp_store = MEMORY")
    return conn


def row_to_book_info(row: sqlite3.Row) -> BookInfo:
    testament_val: Testament = row["testament"]
    return BookInfo(
        book_id=int(row["book_id"]),
        code=str(row["code"]),
        name_ta=str(row["name_ta"]),
        name_en=str(row["name_en"]),
        abbr_ta=str(row["abbr_ta"]),
        abbr_en=str(row["abbr_en"]),
        testament=testament_val,
        canon_order=int(row["canon_order"]),
        chapter_count=int(row["chapter_count"]),
        has_prologue_chapter=bool(row["has_prologue_chapter"]),
        verse_count=int(row["verse_count"]),
        heading_count=int(row["heading_count"]),
        aliases=json.loads(str(row["aliases_json"])),
    )


def row_to_formatting(row: sqlite3.Row) -> FormattingInfo:
    return FormattingInfo(
        has_paragraph_break=bool(row["has_paragraph_break"]),
        has_poetry=bool(row["has_poetry"]),
        poetry_lines=json.loads(str(row["poetry_lines_json"])),
        has_heading_separator=bool(row["has_heading_separator"]),
        heading_parts=json.loads(str(row["heading_parts_json"])),
        merged_range=str(row["merged_range"]) if row["merged_range"] is not None else None,
        footnote_markers=json.loads(str(row["footnote_markers_json"])),
        cross_refs=json.loads(str(row["cross_refs_json"])),
        is_placeholder=bool(row["is_placeholder"]),
        canonical_verse_id=(
            str(row["canonical_verse_id"]) if row["canonical_verse_id"] is not None else None
        ),
    )


def row_to_entry(
    row: sqlite3.Row,
    *,
    include_raw: bool = False,
    include_formatting: bool = False,
    merged_from: str | None = None,
    override_verse_id: str | None = None,
    override_verse: int | None = None,
) -> BibleEntry:
    book_id = int(row["book_id"])
    chapter = int(row["chapter"])
    verse = override_verse if override_verse is not None else int(row["verse"])
    verse_id = override_verse_id if override_verse_id is not None else str(row["verse_id"])
    row_type: RowType = row["row_type"]
    abbr_ta = str(row["abbr_ta"])
    abbr_en = str(row["abbr_en"])

    if row_type == "T":
        ref_ta = heading_reference(abbr_ta, chapter, row["next_verse"])
        ref_en = heading_reference(abbr_en, chapter, row["next_verse"])
    else:
        ref_ta = f"{abbr_ta} {chapter}:{verse}"
        ref_en = f"{abbr_en} {chapter}:{verse}"

    return BibleEntry(
        verse_id=verse_id,
        book_id=book_id,
        book_name_ta=str(row["name_ta"]),
        book_name_en=str(row["name_en"]),
        book_abbr_ta=abbr_ta,
        book_abbr_en=abbr_en,
        chapter=chapter,
        verse=verse,
        row_type=row_type,
        reference_ta=ref_ta,
        reference_en=ref_en,
        text=str(row["clean_txt"]),
        raw_text=str(row["raw_txt"]) if include_raw else None,
        formatting=row_to_formatting(row) if include_formatting else None,
        merged_from=merged_from,
    )
