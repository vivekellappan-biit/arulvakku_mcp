"""Domain service layer for the Tamil Bible MCP server (transport-agnostic)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from tamil_bible_mcp.db import (
    NEXT_VERSE_SQL,
    open_readonly_db,
    row_to_book_info,
    row_to_entry,
)
from tamil_bible_mcp.models import (
    BibleEntry,
    BibleStatsResponse,
    BookInfo,
    BooksResponse,
    ChapterResponse,
    HeadingsResponse,
    PassageResponse,
    ResolvedReference,
    RowType,
    SearchMode,
    SearchResponse,
    Testament,
    TestamentStats,
    VerseResponse,
)
from tamil_bible_mcp.reference_parser import (
    format_reference_en,
    format_reference_ta,
    format_verse_id,
    parse_reference,
    resolve_book,
)
from tamil_bible_mcp.search import search_entries

_ENTRY_JOIN_SQL = f"""
    SELECT e.*, {NEXT_VERSE_SQL} AS next_verse,
        b.name_ta, b.name_en, b.abbr_ta, b.abbr_en, b.testament
    FROM entries e
    JOIN books b ON b.book_id = e.book_id
"""

# A heading stored at verse 0 opens the chapter; one stored at verse N > 0 follows verse N.
_READING_ORDER = (
    "e.verse ASC, CASE WHEN e.row_type = 'V' THEN 1 WHEN e.verse = 0 THEN 0 ELSE 2 END ASC"
)

_MAX_PASSAGE_VERSES = 150
_MAX_CONTEXT_VERSES = 5

_TESTAMENT_LABELS: dict[Testament, tuple[str, str]] = {
    "OT": ("Old Testament", "பழைய ஏற்பாடு"),
    "DC": ("Deuterocanonical Books", "இணைத் திருமுறை நூல்கள்"),
    "NT": ("New Testament", "புதிய ஏற்பாடு"),
}


class TamilBibleService:
    """Thread-safe read-only query service over the normalized Tamil Bible SQLite DB."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path.expanduser().resolve()
        self._conn: sqlite3.Connection = open_readonly_db(self._db_path)

    def close(self) -> None:
        self._conn.close()

    def ping(self) -> bool:
        """Fast readiness check verifying DB connectivity and table presence."""
        row = self._conn.execute("SELECT COUNT(*) FROM books").fetchone()
        return bool(row and int(row[0]) == 75)

    def _fetch_book_info(self, book_id: int) -> BookInfo:
        row = self._conn.execute(
            "SELECT * FROM books WHERE book_id = ?",
            (book_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Book ID {book_id} not found.")
        return row_to_book_info(row)

    def _resolve_placeholder_row(
        self,
        row: sqlite3.Row,
        *,
        include_raw: bool,
        include_formatting: bool,
    ) -> BibleEntry:
        """If row is a 'Same as above' placeholder, return its parent merged verse."""
        if not row["is_placeholder"] or not row["canonical_verse_id"]:
            return row_to_entry(
                row,
                include_raw=include_raw,
                include_formatting=include_formatting,
            )
        parent_vid = str(row["canonical_verse_id"])
        parent = self._conn.execute(
            f"{_ENTRY_JOIN_SQL} WHERE e.verse_id = ? AND e.row_type = 'V'",
            (parent_vid,),
        ).fetchone()
        if parent is None:
            return row_to_entry(
                row,
                include_raw=include_raw,
                include_formatting=include_formatting,
            )
        return row_to_entry(
            parent,
            include_raw=include_raw,
            include_formatting=include_formatting,
            merged_from=parent_vid,
            override_verse_id=str(row["verse_id"]),
            override_verse=int(row["verse"]),
        )

    def list_books(self, testament: Testament | None = None) -> BooksResponse:
        if testament is not None:
            rows = self._conn.execute(
                "SELECT * FROM books WHERE testament = ? ORDER BY canon_order",
                (testament,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM books ORDER BY canon_order").fetchall()
        books = [row_to_book_info(r) for r in rows]
        return BooksResponse(total=len(books), testament_filter=testament, books=books)

    def resolve_reference(self, reference: str) -> ResolvedReference:
        parsed = parse_reference(reference)
        if parsed is None:
            raise ValueError(
                f"Could not parse Bible reference {reference!r}. "
                "Examples: 'மத் 5:3-12', 'தொநூ 1:1', 'John 3:16', 'Psalm 23', '01001001'."
            )
        book, chapter, v_start, v_end = parsed
        vid_start = format_verse_id(book.book_id, chapter, v_start) if v_start is not None else None
        vid_end = format_verse_id(book.book_id, chapter, v_end) if v_end is not None else None
        return ResolvedReference(
            query=reference,
            book_id=book.book_id,
            book_code=book.code,
            book_name_ta=book.name_ta,
            book_name_en=book.name_en,
            abbr_ta=book.abbr_ta,
            abbr_en=book.abbr_en,
            chapter=chapter,
            verse_start=v_start,
            verse_end=v_end,
            verse_id_start=vid_start,
            verse_id_end=vid_end,
            reference_ta=format_reference_ta(book, chapter, v_start, v_end),
            reference_en=format_reference_en(book, chapter, v_start, v_end),
        )

    def get_verse(
        self,
        reference: str,
        *,
        context_before: int = 0,
        context_after: int = 0,
        include_raw: bool = False,
        include_formatting: bool = False,
    ) -> VerseResponse:
        resolved = self.resolve_reference(reference)
        if resolved.verse_start is None:
            raise ValueError(
                f"Reference {reference!r} specifies a whole chapter. "
                "Use `get_chapter` or include a verse number (e.g. 'மத் 5:3')."
            )
        vid = format_verse_id(resolved.book_id, resolved.chapter, resolved.verse_start)
        row = self._conn.execute(
            f"{_ENTRY_JOIN_SQL} WHERE e.verse_id = ? AND e.row_type = 'V'",
            (vid,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Verse not found: {resolved.reference_en} ({vid}).")

        verse_entry = self._resolve_placeholder_row(
            row,
            include_raw=include_raw,
            include_formatting=include_formatting,
        )

        # Nearest preceding section heading in the same chapter
        heading_row = self._conn.execute(
            """
            SELECT clean_txt FROM entries
            WHERE book_id = ? AND chapter = ? AND (verse < ? OR verse = 0) AND row_type = 'T'
            ORDER BY verse DESC
            LIMIT 1
            """,
            (resolved.book_id, resolved.chapter, resolved.verse_start),
        ).fetchone()
        section_heading = str(heading_row["clean_txt"]) if heading_row else None

        before_n = max(0, min(context_before, _MAX_CONTEXT_VERSES))
        after_n = max(0, min(context_after, _MAX_CONTEXT_VERSES))
        ctx_before: list[BibleEntry] = []
        ctx_after: list[BibleEntry] = []

        if before_n > 0:
            b_rows = self._conn.execute(
                f"""
                {_ENTRY_JOIN_SQL}
                WHERE e.book_id = ? AND e.chapter = ? AND e.verse < ?
                  AND e.row_type = 'V' AND e.is_placeholder = 0 AND e.verse_id != ?
                ORDER BY e.verse DESC
                LIMIT ?
                """,
                (
                    resolved.book_id,
                    resolved.chapter,
                    resolved.verse_start,
                    verse_entry.merged_from or "",
                    before_n,
                ),
            ).fetchall()
            ctx_before = [
                row_to_entry(r, include_raw=include_raw, include_formatting=include_formatting)
                for r in reversed(b_rows)
            ]

        if after_n > 0:
            a_rows = self._conn.execute(
                f"""
                {_ENTRY_JOIN_SQL}
                WHERE e.book_id = ? AND e.chapter = ? AND e.verse > ?
                  AND e.row_type = 'V' AND e.is_placeholder = 0
                ORDER BY e.verse ASC
                LIMIT ?
                """,
                (resolved.book_id, resolved.chapter, resolved.verse_start, after_n),
            ).fetchall()
            ctx_after = [
                row_to_entry(r, include_raw=include_raw, include_formatting=include_formatting)
                for r in a_rows
            ]

        return VerseResponse(
            verse=verse_entry,
            section_heading=section_heading,
            context_before=ctx_before,
            context_after=ctx_after,
        )

    def get_passage(
        self,
        reference: str,
        *,
        include_headings: bool = True,
        include_raw: bool = False,
        include_formatting: bool = False,
        deduplicate_merged: bool = True,
    ) -> PassageResponse:
        resolved = self.resolve_reference(reference)
        v_start = resolved.verse_start if resolved.verse_start is not None else 0
        v_end = resolved.verse_end if resolved.verse_end is not None else 999
        type_clause = "" if include_headings else "AND e.row_type = 'V'"
        # A range takes the headings that introduce its verses; a whole chapter takes all.
        h_start, h_end = v_start, v_end
        if resolved.verse_start is not None:
            h_start, h_end = max(v_start - 1, 0), v_end - 1

        rows = self._conn.execute(
            f"""
            {_ENTRY_JOIN_SQL}
            WHERE e.book_id = ? AND e.chapter = ?
              AND e.verse BETWEEN CASE e.row_type WHEN 'T' THEN ? ELSE ? END
                              AND CASE e.row_type WHEN 'T' THEN ? ELSE ? END
              {type_clause}
            ORDER BY {_READING_ORDER}
            LIMIT ?
            """,
            (
                resolved.book_id,
                resolved.chapter,
                h_start,
                v_start,
                h_end,
                v_end,
                _MAX_PASSAGE_VERSES + 1,
            ),
        ).fetchall()

        if not any(r["row_type"] == "V" for r in rows):
            raise LookupError(f"Passage not found: {resolved.reference_en}.")

        truncated = len(rows) > _MAX_PASSAGE_VERSES
        rows = rows[:_MAX_PASSAGE_VERSES]

        entries: list[BibleEntry] = []
        seen_canonical: set[str] = set()
        for r in rows:
            if r["is_placeholder"]:
                if deduplicate_merged and r["canonical_verse_id"] in seen_canonical:
                    continue
                entry = self._resolve_placeholder_row(
                    r,
                    include_raw=include_raw,
                    include_formatting=include_formatting,
                )
                seen_canonical.add(str(r["canonical_verse_id"]))
            else:
                if r["row_type"] == "V":
                    seen_canonical.add(str(r["verse_id"]))
                entry = row_to_entry(
                    r,
                    include_raw=include_raw,
                    include_formatting=include_formatting,
                )
            entries.append(entry)

        return PassageResponse(
            reference=resolved,
            count=len(entries),
            truncated=truncated,
            entries=entries,
        )

    def get_chapter(
        self,
        book_ref: str | int,
        chapter: int,
        *,
        include_headings: bool = True,
        include_raw: bool = False,
        include_formatting: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> ChapterResponse:
        canonical = resolve_book(book_ref)
        if canonical is None:
            raise ValueError(f"Unknown book reference: {book_ref!r}.")
        book_info = self._fetch_book_info(canonical.book_id)

        counts_row = self._conn.execute(
            """
            SELECT
                SUM(CASE WHEN row_type = 'V' THEN 1 ELSE 0 END) AS v_cnt,
                SUM(CASE WHEN row_type = 'T' THEN 1 ELSE 0 END) AS t_cnt
            FROM entries
            WHERE book_id = ? AND chapter = ?
            """,
            (canonical.book_id, chapter),
        ).fetchone()
        v_cnt = int(counts_row["v_cnt"] or 0)
        t_cnt = int(counts_row["t_cnt"] or 0)
        if v_cnt == 0 and t_cnt == 0:
            raise LookupError(f"Chapter not found: {canonical.abbr_en} {chapter}.")

        type_clause = "" if include_headings else "AND e.row_type = 'V'"
        safe_offset = max(0, offset)
        safe_limit = max(1, min(limit, 250))

        total_row = self._conn.execute(
            f"""
            SELECT COUNT(*) FROM entries e
            WHERE e.book_id = ? AND e.chapter = ? {type_clause}
            """,
            (canonical.book_id, chapter),
        ).fetchone()
        total_entries = int(total_row[0])

        rows = self._conn.execute(
            f"""
            {_ENTRY_JOIN_SQL}
            WHERE e.book_id = ? AND e.chapter = ? {type_clause}
            ORDER BY {_READING_ORDER}
            LIMIT ? OFFSET ?
            """,
            (canonical.book_id, chapter, safe_limit, safe_offset),
        ).fetchall()

        entries = [
            self._resolve_placeholder_row(
                r,
                include_raw=include_raw,
                include_formatting=include_formatting,
            )
            for r in rows
        ]

        return ChapterResponse(
            book=book_info,
            chapter=chapter,
            reference_ta=format_reference_ta(canonical, chapter),
            reference_en=format_reference_en(canonical, chapter),
            verse_count=v_cnt,
            heading_count=t_cnt,
            total_entries=total_entries,
            offset=safe_offset,
            limit=safe_limit,
            has_more=total_entries > safe_offset + len(entries),
            entries=entries,
        )

    def search(
        self,
        query: str,
        *,
        mode: SearchMode = "auto",
        book_ref: str | int | None = None,
        testament: Testament | None = None,
        row_type: RowType | None = None,
        offset: int = 0,
        limit: int = 20,
        include_raw: bool = False,
        include_formatting: bool = False,
    ) -> SearchResponse:
        book_id: int | None = None
        if book_ref is not None and str(book_ref).strip():
            book = resolve_book(book_ref)
            if book is None:
                raise ValueError(f"Unknown book filter: {book_ref!r}.")
            book_id = book.book_id

        safe_offset = max(0, offset)
        safe_limit = max(1, min(limit, 50))
        return search_entries(
            self._conn,
            query=query,
            mode=mode,
            book_id=book_id,
            testament=testament,
            row_type=row_type,
            offset=safe_offset,
            limit=safe_limit,
            include_raw=include_raw,
            include_formatting=include_formatting,
        )

    def get_section_headings(
        self,
        *,
        book_ref: str | int | None = None,
        testament: Testament | None = None,
        query: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> HeadingsResponse:
        book_id: int | None = None
        if book_ref is not None and str(book_ref).strip():
            book = resolve_book(book_ref)
            if book is None:
                raise ValueError(f"Unknown book reference: {book_ref!r}.")
            book_id = book.book_id

        safe_offset = max(0, offset)
        safe_limit = max(1, min(limit, 150))

        if query and query.strip():
            s_resp = search_entries(
                self._conn,
                query=query,
                mode="auto",
                book_id=book_id,
                testament=testament,
                row_type="T",
                offset=safe_offset,
                limit=safe_limit,
            )
            headings = [
                BibleEntry(
                    verse_id=h.verse_id,
                    book_id=h.book_id,
                    book_name_ta=h.book_name_ta,
                    book_name_en=h.book_name_en,
                    book_abbr_ta=h.abbr_ta,
                    book_abbr_en=h.abbr_en,
                    chapter=h.chapter,
                    verse=h.verse,
                    row_type="T",
                    reference_ta=h.reference_ta,
                    reference_en=h.reference_en,
                    text=h.text,
                )
                for h in s_resp.hits
            ]
            return HeadingsResponse(
                total_returned=len(headings),
                book_id=book_id,
                testament=testament,
                query=query,
                offset=safe_offset,
                limit=safe_limit,
                has_more=s_resp.has_more,
                headings=headings,
            )

        clauses = ["e.row_type = 'T'"]
        params: list[object] = []
        if book_id is not None:
            clauses.append("e.book_id = ?")
            params.append(book_id)
        if testament is not None:
            clauses.append("b.testament = ?")
            params.append(testament)
        where_sql = " AND ".join(clauses)

        rows = self._conn.execute(
            f"""
            {_ENTRY_JOIN_SQL}
            WHERE {where_sql}
            ORDER BY e.book_id ASC, e.chapter ASC, e.verse ASC
            LIMIT ? OFFSET ?
            """,
            [*params, safe_limit + 1, safe_offset],
        ).fetchall()

        has_more = len(rows) > safe_limit
        headings = [row_to_entry(r) for r in rows[:safe_limit]]
        return HeadingsResponse(
            total_returned=len(headings),
            book_id=book_id,
            testament=testament,
            query=None,
            offset=safe_offset,
            limit=safe_limit,
            has_more=has_more,
            headings=headings,
        )

    def get_random_verse(
        self,
        *,
        book_ref: str | int | None = None,
        testament: Testament | None = None,
        include_raw: bool = False,
        include_formatting: bool = False,
    ) -> BibleEntry:
        clauses = ["e.row_type = 'V'", "e.is_placeholder = 0", "length(e.clean_txt) >= 35"]
        params: list[object] = []
        if book_ref is not None and str(book_ref).strip():
            book = resolve_book(book_ref)
            if book is None:
                raise ValueError(f"Unknown book reference: {book_ref!r}.")
            clauses.append("e.book_id = ?")
            params.append(book.book_id)
        if testament is not None:
            clauses.append("b.testament = ?")
            params.append(testament)

        where_sql = " AND ".join(clauses)
        row = self._conn.execute(
            f"""
            {_ENTRY_JOIN_SQL}
            WHERE {where_sql}
            ORDER BY RANDOM()
            LIMIT 1
            """,
            params,
        ).fetchone()
        if row is None:
            raise LookupError("No matching verse found for the requested filter.")
        return row_to_entry(row, include_raw=include_raw, include_formatting=include_formatting)

    def get_stats(self) -> BibleStatsResponse:
        meta_rows = self._conn.execute("SELECT key, value FROM metadata").fetchall()
        meta = {str(r["key"]): str(r["value"]) for r in meta_rows}

        t_rows = self._conn.execute(
            """
            SELECT
                testament,
                COUNT(*) AS book_count,
                SUM(chapter_count + has_prologue_chapter) AS chapter_count,
                SUM(verse_count) AS verse_count,
                SUM(heading_count) AS heading_count
            FROM books
            GROUP BY testament
            ORDER BY CASE testament WHEN 'OT' THEN 1 WHEN 'DC' THEN 2 ELSE 3 END
            """
        ).fetchall()

        testaments: list[TestamentStats] = []
        for r in t_rows:
            t_code: Testament = r["testament"]
            lbl_en, lbl_ta = _TESTAMENT_LABELS[t_code]
            testaments.append(
                TestamentStats(
                    testament=t_code,
                    label_en=lbl_en,
                    label_ta=lbl_ta,
                    book_count=int(r["book_count"]),
                    chapter_count=int(r["chapter_count"]),
                    verse_count=int(r["verse_count"]),
                    heading_count=int(r["heading_count"]),
                )
            )

        return BibleStatsResponse(
            translation=meta.get("translation", "திருவிவிலியம்"),
            translation_en=meta.get("translation_en", "Tamil Catholic Bible"),
            source_engine=meta.get("source_engine", "MariaDB"),
            source_charset_declared=meta.get("source_charset_declared", "utf8mb3"),
            runtime_engine=meta.get("runtime_engine", "SQLite + FTS5"),
            unicode_normalization=meta.get("unicode_normalization", "NFC"),
            total_rows=int(meta.get("total_rows", "0")),
            verse_rows=int(meta.get("verse_rows", "0")),
            heading_rows=int(meta.get("heading_rows", "0")),
            placeholder_rows_resolved=int(meta.get("placeholder_rows_resolved", "0")),
            book_count=int(meta.get("book_count", "75")),
            chapter_pairs=int(meta.get("chapter_pairs", "0")),
            unique_tamil_tokens=(
                int(meta["unique_tamil_tokens"]) if "unique_tamil_tokens" in meta else None
            ),
            db_size_bytes=self._db_path.stat().st_size,
            testaments=testaments,
            search_capabilities=[
                "exact (FTS5 unicode61 remove_diacritics=0)",
                "phrase (exact Tamil phrase matching)",
                "prefix (word prefix expansion)",
                "stem (rule-based Tamil morphological suffix stemmer + sandhi stripping)",
                "trigram (FTS5 character trigram for agglutinative inflections)",
                "auto (Reciprocal Rank Fusion across all tiers)",
            ],
            built_at=meta.get("built_at", ""),
        )
