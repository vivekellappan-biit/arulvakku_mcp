"""Idempotent read-only ETL: MariaDB phpMyAdmin SQL dump -> normalized SQLite + FTS5.

NEVER modifies, moves, or overwrites the source `.sql` backup file.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from tamil_bible_mcp.books_data import BOOKS_BY_ID, CANONICAL_BOOKS
from tamil_bible_mcp.config import get_settings
from tamil_bible_mcp.text_utils import TAMIL_WORD_RE, parse_editorial_text

_TUPLE_RE = re.compile(r"^\((\d{8}), '((?:\\.|[^'])*)', '([^']*)'\)[,;]$")
_ESCAPE_MAP = {
    "0": "\0",
    "'": "'",
    '"': '"',
    "b": "\b",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "Z": "\x1a",
    "\\": "\\",
}


def _mysql_unescape(raw: str) -> str:
    """Unescape MySQL/MariaDB single-quoted string literal escapes."""
    if "\\" not in raw:
        return raw
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            out.append(_ESCAPE_MAP.get(raw[i + 1], raw[i + 1]))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_sql_dump(sql_path: Path) -> tuple[list[tuple[str, str, str]], dict[str, str]]:
    """Read-only parser for phpMyAdmin `t_mybibleview.sql` dump."""
    if not sql_path.exists():
        raise FileNotFoundError(f"SQL backup not found: {sql_path}")

    meta = {
        "source_engine": "MariaDB/MySQL (unknown version)",
        "source_charset": "utf8mb3",
    }
    rows: list[tuple[str, str, str]] = []

    # Open strictly read-only in binary mode and decode as UTF-8
    with sql_path.open("rb") as fh:
        raw_bytes = fh.read()
    text = raw_bytes.decode("utf-8")

    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("-- Server version:"):
            meta["source_engine"] = stripped.removeprefix("-- Server version:").strip()
        elif "DEFAULT CHARSET=" in stripped and "CREATE TABLE" not in stripped:
            m_cs = re.search(r"DEFAULT CHARSET=(\S+)", stripped)
            if m_cs:
                meta["source_charset"] = m_cs.group(1).rstrip(";")
        elif stripped.startswith("("):
            match = _TUPLE_RE.match(stripped)
            if not match:
                raise ValueError(f"Unparseable tuple at line {line_no}: {stripped[:120]}")
            verse_id = match.group(1)
            raw_txt = _mysql_unescape(match.group(2))
            row_type = match.group(3)
            if row_type not in ("V", "T"):
                raise ValueError(f"Unexpected row type {row_type!r} at line {line_no}")
            rows.append((verse_id, raw_txt, row_type))

    if not rows:
        raise ValueError(f"No data rows found in SQL dump: {sql_path}")

    return rows, meta


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;
        PRAGMA page_size = 4096;
        PRAGMA journal_mode = DELETE;

        CREATE TABLE books (
            book_id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name_ta TEXT NOT NULL,
            name_en TEXT NOT NULL,
            abbr_ta TEXT NOT NULL,
            abbr_en TEXT NOT NULL,
            testament TEXT NOT NULL CHECK (testament IN ('OT', 'DC', 'NT')),
            canon_order INTEGER NOT NULL UNIQUE,
            chapter_count INTEGER NOT NULL,
            has_prologue_chapter INTEGER NOT NULL DEFAULT 0,
            verse_count INTEGER NOT NULL,
            heading_count INTEGER NOT NULL,
            aliases_json TEXT NOT NULL DEFAULT '[]'
        );

        CREATE TABLE entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            verse_id TEXT NOT NULL,
            book_id INTEGER NOT NULL REFERENCES books(book_id),
            chapter INTEGER NOT NULL,
            verse INTEGER NOT NULL,
            row_type TEXT NOT NULL CHECK (row_type IN ('V', 'T')),
            raw_txt TEXT NOT NULL,
            clean_txt TEXT NOT NULL,
            search_txt TEXT NOT NULL,
            has_paragraph_break INTEGER NOT NULL DEFAULT 0,
            has_poetry INTEGER NOT NULL DEFAULT 0,
            poetry_lines_json TEXT NOT NULL DEFAULT '[]',
            has_heading_separator INTEGER NOT NULL DEFAULT 0,
            heading_parts_json TEXT NOT NULL DEFAULT '[]',
            merged_range TEXT,
            footnote_markers_json TEXT NOT NULL DEFAULT '[]',
            cross_refs_json TEXT NOT NULL DEFAULT '[]',
            is_placeholder INTEGER NOT NULL DEFAULT 0,
            canonical_verse_id TEXT,
            UNIQUE (verse_id, row_type)
        );

        CREATE INDEX idx_entries_book_ch_v ON entries (book_id, chapter, verse, row_type);
        CREATE INDEX idx_entries_type_book ON entries (row_type, book_id);
        CREATE INDEX idx_entries_canonical ON entries (canonical_verse_id)
            WHERE canonical_verse_id IS NOT NULL;
        CREATE INDEX idx_entries_verse_id ON entries (verse_id);

        CREATE TABLE metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        -- Word-level FTS5 index. M* keeps Tamil vowel signs/pulli inside the word;
        -- without it they act as separators and unrelated words match.
        CREATE VIRTUAL TABLE entries_fts_word USING fts5(
            search_txt,
            content='entries',
            content_rowid='id',
            tokenize="unicode61 remove_diacritics 0 categories 'L* M* N* Co'"
        );

        -- Character trigram FTS5 index for Tamil agglutinative inflections & sandhi stems
        CREATE VIRTUAL TABLE entries_fts_trigram USING fts5(
            search_txt,
            content='entries',
            content_rowid='id',
            tokenize='trigram'
        );
        """
    )


def build_database(sql_path: Path, db_path: Path) -> dict[str, int | str]:
    """Build normalized read-only SQLite + FTS5 database atomically."""
    raw_rows, source_meta = parse_sql_dump(sql_path)

    # First pass: compute per-book stats and resolve placeholders
    book_chapters: dict[int, set[int]] = collections.defaultdict(set)
    book_has_ch0: set[int] = set()
    book_v_count: collections.Counter[int] = collections.Counter()
    book_t_count: collections.Counter[int] = collections.Counter()
    unique_tamil_tokens: set[str] = set()

    prepared_entries: list[tuple[object, ...]] = []
    last_real_verse_by_ch: dict[tuple[int, int], str] = {}
    placeholder_count = 0
    verse_count = 0
    heading_count = 0

    for verse_id, raw_txt, row_type in raw_rows:
        book_id = int(verse_id[0:2])
        chapter = int(verse_id[2:5])
        verse = int(verse_id[5:8])

        if book_id not in BOOKS_BY_ID:
            raise ValueError(f"Unknown book_id {book_id} in verse_id {verse_id}")

        if chapter == 0:
            book_has_ch0.add(book_id)
        else:
            book_chapters[book_id].add(chapter)

        if row_type == "V":
            book_v_count[book_id] += 1
            verse_count += 1
        else:
            book_t_count[book_id] += 1
            heading_count += 1

        parsed = parse_editorial_text(raw_txt, row_type)
        canonical_vid: str | None = None
        if parsed.is_placeholder:
            placeholder_count += 1
            canonical_vid = last_real_verse_by_ch.get((book_id, chapter))
        elif row_type == "V":
            last_real_verse_by_ch[(book_id, chapter)] = verse_id

        if parsed.search_txt:
            unique_tamil_tokens.update(TAMIL_WORD_RE.findall(parsed.search_txt))

        prepared_entries.append(
            (
                verse_id,
                book_id,
                chapter,
                verse,
                row_type,
                raw_txt,
                parsed.clean_txt,
                parsed.search_txt,
                int(parsed.has_paragraph_break),
                int(parsed.has_poetry),
                json.dumps(parsed.poetry_lines, ensure_ascii=False),
                int(parsed.has_heading_separator),
                json.dumps(parsed.heading_parts, ensure_ascii=False),
                parsed.merged_range,
                json.dumps(parsed.footnote_markers, ensure_ascii=False),
                json.dumps(parsed.cross_refs, ensure_ascii=False),
                int(parsed.is_placeholder),
                canonical_vid,
            )
        )

    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_suffix(db_path.suffix + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(str(tmp_path))
    try:
        _create_schema(conn)

        conn.executemany(
            """
            INSERT INTO books (
                book_id, code, name_ta, name_en, abbr_ta, abbr_en,
                testament, canon_order, chapter_count, has_prologue_chapter,
                verse_count, heading_count, aliases_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    b.book_id,
                    b.code,
                    b.name_ta,
                    b.name_en,
                    b.abbr_ta,
                    b.abbr_en,
                    b.testament,
                    b.book_id,
                    len(book_chapters[b.book_id]),
                    int(b.book_id in book_has_ch0),
                    book_v_count[b.book_id],
                    book_t_count[b.book_id],
                    json.dumps(list(b.aliases), ensure_ascii=False),
                )
                for b in CANONICAL_BOOKS
            ],
        )

        conn.executemany(
            """
            INSERT INTO entries (
                verse_id, book_id, chapter, verse, row_type,
                raw_txt, clean_txt, search_txt,
                has_paragraph_break, has_poetry, poetry_lines_json,
                has_heading_separator, heading_parts_json, merged_range,
                footnote_markers_json, cross_refs_json,
                is_placeholder, canonical_verse_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            prepared_entries,
        )

        # Populate both FTS5 indexes excluding 'Same as above' placeholders
        conn.execute(
            """
            INSERT INTO entries_fts_word (rowid, search_txt)
            SELECT id, search_txt FROM entries WHERE is_placeholder = 0
            """
        )
        conn.execute(
            """
            INSERT INTO entries_fts_trigram (rowid, search_txt)
            SELECT id, search_txt FROM entries WHERE is_placeholder = 0
            """
        )

        built_at = datetime.now(UTC).isoformat(timespec="seconds")
        chapter_pairs = sum(len(chs) for chs in book_chapters.values()) + len(book_has_ch0)
        metadata_rows = [
            ("translation", "திருவிவிலியம் (பொது மொழிபெயர்ப்பு)"),
            ("translation_en", "Tamil Catholic Bible (Common Translation)"),
            ("source_engine", source_meta["source_engine"]),
            ("source_charset_declared", source_meta["source_charset"]),
            ("runtime_engine", f"SQLite {sqlite3.sqlite_version} + FTS5"),
            ("unicode_normalization", "NFC (raw_txt preserved verbatim)"),
            ("total_rows", str(len(prepared_entries))),
            ("verse_rows", str(verse_count)),
            ("heading_rows", str(heading_count)),
            ("placeholder_rows_resolved", str(placeholder_count)),
            ("book_count", str(len(CANONICAL_BOOKS))),
            ("chapter_pairs", str(chapter_pairs)),
            ("unique_tamil_tokens", str(len(unique_tamil_tokens))),
            ("built_at", built_at),
        ]
        conn.executemany("INSERT INTO metadata (key, value) VALUES (?, ?)", metadata_rows)

        # Optimize FTS5 segments and analyze statistics for fast read-only queries
        conn.execute("INSERT INTO entries_fts_word(entries_fts_word) VALUES('optimize')")
        conn.execute("INSERT INTO entries_fts_trigram(entries_fts_trigram) VALUES('optimize')")
        conn.execute("ANALYZE")
        conn.commit()
        conn.execute("VACUUM")

        # Integrity check
        check = conn.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError(f"SQLite integrity check failed: {check}")
    except Exception:
        conn.close()
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    else:
        conn.close()

    os.replace(tmp_path, db_path)
    return {
        "db_path": str(db_path),
        "db_size_bytes": db_path.stat().st_size,
        "total_rows": len(prepared_entries),
        "verse_rows": verse_count,
        "heading_rows": heading_count,
        "placeholder_rows_resolved": placeholder_count,
        "book_count": len(CANONICAL_BOOKS),
        "chapter_pairs": chapter_pairs,
        "unique_tamil_tokens": len(unique_tamil_tokens),
        "built_at": built_at,
    }


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        description="Build read-only SQLite + FTS5 database from Tamil Bible SQL backup."
    )
    parser.add_argument(
        "--sql-path",
        type=Path,
        default=settings.source_sql_path,
        help="Path to the original .sql backup (opened strictly read-only).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=settings.tamil_bible_db_path,
        help="Destination path for the generated SQLite database.",
    )
    args = parser.parse_args(argv)

    summary = build_database(args.sql_path.expanduser(), args.db_path.expanduser())
    print(json.dumps(summary, ensure_ascii=False, indent=2), file=sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
