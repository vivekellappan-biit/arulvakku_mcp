"""Strict Pydantic v2 response models for the Tamil Bible MCP server."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Testament = Literal["OT", "DC", "NT"]
RowType = Literal["V", "T"]
SearchMode = Literal["auto", "exact", "phrase", "prefix", "trigram", "stem"]


class BookInfo(BaseModel):
    """Canonical metadata for a book in the 75-book Tamil Catholic Bible."""

    book_id: int
    code: str
    name_ta: str
    name_en: str
    abbr_ta: str
    abbr_en: str
    testament: Testament
    canon_order: int
    chapter_count: int
    has_prologue_chapter: bool = False
    verse_count: int
    heading_count: int
    aliases: list[str] = Field(default_factory=list)


class FormattingInfo(BaseModel):
    """Structured editorial/presentation metadata extracted from raw dump markers."""

    has_paragraph_break: bool = False
    has_poetry: bool = False
    poetry_lines: list[str] = Field(default_factory=list)
    has_heading_separator: bool = False
    heading_parts: list[str] = Field(default_factory=list)
    merged_range: str | None = None
    footnote_markers: list[str] = Field(default_factory=list)
    cross_refs: list[str] = Field(default_factory=list)
    is_placeholder: bool = False
    canonical_verse_id: str | None = None


class BibleEntry(BaseModel):
    """A verse or section heading entry."""

    verse_id: str
    book_id: int
    book_name_ta: str
    book_name_en: str
    book_abbr_ta: str
    book_abbr_en: str
    chapter: int
    verse: int
    row_type: RowType
    reference_ta: str
    reference_en: str
    text: str
    raw_text: str | None = None
    formatting: FormattingInfo | None = None
    merged_from: str | None = None


class ResolvedReference(BaseModel):
    """Canonical parsed Bible citation."""

    query: str
    book_id: int
    book_code: str
    book_name_ta: str
    book_name_en: str
    abbr_ta: str
    abbr_en: str
    chapter: int
    verse_start: int | None = None
    verse_end: int | None = None
    verse_id_start: str | None = None
    verse_id_end: str | None = None
    reference_ta: str
    reference_en: str


class VerseResponse(BaseModel):
    """Response for a single-verse lookup."""

    verse: BibleEntry
    section_heading: str | None = None
    context_before: list[BibleEntry] = Field(default_factory=list)
    context_after: list[BibleEntry] = Field(default_factory=list)


class PassageResponse(BaseModel):
    """Response for a verse range lookup."""

    reference: ResolvedReference
    count: int
    truncated: bool = False
    entries: list[BibleEntry]


class ChapterResponse(BaseModel):
    """Response for a full chapter lookup with interleaved headings."""

    book: BookInfo
    chapter: int
    reference_ta: str
    reference_en: str
    verse_count: int
    heading_count: int
    total_entries: int
    offset: int
    limit: int
    has_more: bool
    entries: list[BibleEntry]


class SearchHit(BaseModel):
    """A single search match with snippet, score, and strategy attribution."""

    verse_id: str
    book_id: int
    book_name_ta: str
    book_name_en: str
    abbr_ta: str
    abbr_en: str
    testament: Testament
    chapter: int
    verse: int
    row_type: RowType
    reference_ta: str
    reference_en: str
    text: str
    snippet: str
    score: float
    match_strategies: list[str] = Field(default_factory=list)
    raw_text: str | None = None
    formatting: FormattingInfo | None = None


class SearchResponse(BaseModel):
    """Response for multi-tier Tamil search."""

    query: str
    normalized_query: str
    stem_terms: list[str] = Field(default_factory=list)
    mode_requested: SearchMode
    strategies_used: list[str] = Field(default_factory=list)
    total_returned: int
    offset: int
    limit: int
    has_more: bool
    hits: list[SearchHit]


class BooksResponse(BaseModel):
    """Response listing Bible books."""

    total: int
    testament_filter: Testament | None = None
    books: list[BookInfo]


class HeadingsResponse(BaseModel):
    """Response containing section/chapter headings."""

    total_returned: int
    book_id: int | None = None
    testament: Testament | None = None
    query: str | None = None
    offset: int
    limit: int
    has_more: bool
    headings: list[BibleEntry]


class TestamentStats(BaseModel):
    """Per-testament summary counts."""

    testament: Testament
    label_en: str
    label_ta: str
    book_count: int
    chapter_count: int
    verse_count: int
    heading_count: int


class BibleStatsResponse(BaseModel):
    """Corpus statistics, encoding metadata, and server capabilities."""

    translation: str
    translation_en: str
    source_engine: str
    source_charset_declared: str
    runtime_engine: str
    unicode_normalization: str
    total_rows: int
    verse_rows: int
    heading_rows: int
    placeholder_rows_resolved: int
    book_count: int
    chapter_pairs: int
    unique_tamil_tokens: int | None = None
    db_size_bytes: int
    testaments: list[TestamentStats]
    search_capabilities: list[str]
    built_at: str
