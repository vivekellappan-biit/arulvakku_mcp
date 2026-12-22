"""Concise human-readable text formatters and compact structured JSON builders."""

from __future__ import annotations

from typing import Any

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel

from tamil_bible_mcp.models import (
    BibleEntry,
    BibleStatsResponse,
    BooksResponse,
    ChapterResponse,
    HeadingsResponse,
    PassageResponse,
    ResolvedReference,
    SearchResponse,
    VerseResponse,
)


def _strip_empty_optionals(data: dict[str, Any]) -> dict[str, Any]:
    """Remove keys that are None or empty optional lists/dicts from response payloads."""
    cleaned: dict[str, Any] = {}
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, dict):
            nested = _strip_empty_optionals(value)
            if nested:
                cleaned[key] = nested
            continue
        if isinstance(value, list):
            if key in (
                "context_before",
                "context_after",
                "poetry_lines",
                "heading_parts",
                "footnote_markers",
                "cross_refs",
            ) and not value:
                continue
            cleaned[key] = [
                _strip_empty_optionals(item) if isinstance(item, dict) else item
                for item in value
            ]
            continue
        cleaned[key] = value
    return cleaned


def build_tool_result(model: BaseModel, text: str) -> CallToolResult:
    """Return a CallToolResult with concise text and compact structuredContent."""
    dumped = model.model_dump(mode="json", by_alias=True, exclude_none=True)
    compact = _strip_empty_optionals(dumped)
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structuredContent=compact,
        isError=False,
    )


def format_entry_line(entry: BibleEntry) -> str:
    if entry.row_type == "T":
        return f"[{entry.text}]"
    merged = f" (merged from {entry.merged_from})" if entry.merged_from else ""
    return f"{entry.reference_ta} ({entry.reference_en}){merged}: {entry.text}"


def format_resolved_reference(res: ResolvedReference) -> str:
    return (
        f"{res.reference_ta} ({res.reference_en}) — "
        f"{res.book_name_ta} / {res.book_name_en} [book {res.book_id}, {res.book_code}]"
    )


def format_verse_response(res: VerseResponse) -> str:
    lines: list[str] = []
    if res.context_before:
        for e in res.context_before:
            lines.append(f"  {e.reference_ta}: {e.text}")
    header = f"{res.verse.reference_ta} ({res.verse.reference_en})"
    if res.verse.merged_from:
        header += f" [merged from {res.verse.merged_from}]"
    lines.append(header)
    if res.section_heading:
        lines.append(f"[{res.section_heading}]")
    lines.append(res.verse.text)
    if res.verse.raw_text is not None:
        lines.append(f"RAW: {res.verse.raw_text}")
    if res.context_after:
        for e in res.context_after:
            lines.append(f"  {e.reference_ta}: {e.text}")
    return "\n".join(lines)


def format_passage_response(res: PassageResponse) -> str:
    header = (
        f"{res.reference.reference_ta} ({res.reference.reference_en}) — "
        f"{res.count} entries"
    )
    if res.truncated:
        header += " [truncated]"
    lines = [header, *(format_entry_line(e) for e in res.entries)]
    return "\n".join(lines)


def format_chapter_response(res: ChapterResponse) -> str:
    header = (
        f"{res.reference_ta} ({res.reference_en}) — "
        f"{res.verse_count} verses, {res.heading_count} headings"
    )
    if res.has_more:
        end_idx = res.offset + len(res.entries)
        header += f" (showing {res.offset + 1}-{end_idx} of {res.total_entries})"
    lines = [header, *(format_entry_line(e) for e in res.entries)]
    return "\n".join(lines)


def format_search_response(res: SearchResponse) -> str:
    if not res.hits:
        return f"No matches for '{res.query}' (mode={res.mode_requested})."
    strats = ", ".join(res.strategies_used)
    header = (
        f"Search '{res.query}' — {res.total_returned} hit(s)"
        f"{' [more available]' if res.has_more else ''} [{strats}]"
    )
    lines = [header]
    for h in res.hits:
        lines.append(f"- {h.reference_ta} ({h.reference_en}) [{h.score:.2f}]: {h.snippet}")
    return "\n".join(lines)


def format_books_response(res: BooksResponse) -> str:
    lines = [f"{res.total} books" + (f" ({res.testament_filter})" if res.testament_filter else "")]
    for b in res.books:
        ch_note = f"{b.chapter_count}+prologue" if b.has_prologue_chapter else str(b.chapter_count)
        lines.append(
            f"{b.book_id:02d}. {b.name_ta} ({b.abbr_ta}) — {b.name_en} ({b.abbr_en}) "
            f"[{b.testament}, {ch_note} ch, {b.verse_count} v]"
        )
    return "\n".join(lines)


def format_headings_response(res: HeadingsResponse) -> str:
    lines = [
        f"{res.total_returned} heading(s)"
        + (f" matching '{res.query}'" if res.query else "")
        + (" [more available]" if res.has_more else "")
    ]
    for h in res.headings:
        lines.append(f"- {h.reference_ta} ({h.reference_en}): {h.text}")
    return "\n".join(lines)


def format_stats_response(res: BibleStatsResponse) -> str:
    lines = [
        f"{res.translation} — {res.translation_en}",
        f"{res.book_count} books, {res.chapter_pairs} chapter pairs, "
        f"{res.verse_rows} verses, {res.heading_rows} headings "
        f"({res.placeholder_rows_resolved} merged placeholders resolved)",
        f"Runtime: {res.runtime_engine} | Normalization: {res.unicode_normalization}",
    ]
    for t in res.testaments:
        lines.append(
            f"- {t.testament} ({t.label_en}): {t.book_count} books, {t.verse_count} verses"
        )
    return "\n".join(lines)
