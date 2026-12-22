"""Multi-tier Tamil search engine backed by SQLite FTS5 (unicode61 + trigram + stemmer)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from tamil_bible_mcp.db import NEXT_VERSE_SQL, heading_reference, row_to_formatting
from tamil_bible_mcp.models import (
    RowType,
    SearchHit,
    SearchMode,
    SearchResponse,
    Testament,
)
from tamil_bible_mcp.text_utils import (
    escape_fts5_term,
    expand_stem_terms,
    extract_search_tokens,
    normalize_for_search,
)

# Reciprocal Rank Fusion smoothing constant
_RRF_K = 60.0

# Candidates taken per strategy. Fixed, so every page is cut from the same ranking.
_FETCH_LIMIT = 400

# Strategy weights (adjacent stems > phrase > exact > prefix > stem > trigram)
_STRATEGY_WEIGHTS: dict[str, float] = {
    "phrase": 1.6,
    "exact": 1.35,
    "prefix": 1.15,
    "stem": 1.05,
    "stem_phrase": 6.0,
    "trigram": 0.90,
}

_SELECT_BASE = """
    SELECT
        e.id,
        e.verse_id,
        e.book_id,
        e.chapter,
        e.verse,
        e.row_type,
        {next_verse} AS next_verse,
        e.raw_txt,
        e.clean_txt,
        e.has_paragraph_break,
        e.has_poetry,
        e.poetry_lines_json,
        e.has_heading_separator,
        e.heading_parts_json,
        e.merged_range,
        e.footnote_markers_json,
        e.cross_refs_json,
        e.is_placeholder,
        e.canonical_verse_id,
        b.name_ta,
        b.name_en,
        b.abbr_ta,
        b.abbr_en,
        b.testament,
        bm25({fts_table}) AS bm25_score,
        snippet({fts_table}, 0, '«', '»', '…', 24) AS hit_snippet
    FROM {fts_table}
    JOIN entries e ON e.id = {fts_table}.rowid
    JOIN books b ON b.book_id = e.book_id
    WHERE {fts_table} MATCH ?
      AND e.is_placeholder = 0
"""


@dataclass(slots=True)
class _FusedCandidate:
    row: sqlite3.Row
    rrf_score: float = 0.0
    strategies: list[str] = field(default_factory=list)
    best_snippet: str = ""


def _build_filters(
    *,
    book_id: int | None,
    testament: Testament | None,
    row_type: RowType | None,
) -> tuple[str, list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    if book_id is not None:
        clauses.append("AND e.book_id = ?")
        params.append(book_id)
    if testament is not None:
        clauses.append("AND b.testament = ?")
        params.append(testament)
    if row_type is not None:
        clauses.append("AND e.row_type = ?")
        params.append(row_type)
    return " ".join(clauses), params


def _run_fts(
    conn: sqlite3.Connection,
    *,
    fts_table: str,
    match_expr: str,
    book_id: int | None,
    testament: Testament | None,
    row_type: RowType | None,
    fetch_limit: int,
) -> list[sqlite3.Row]:
    if not match_expr:
        return []
    filter_sql, filter_params = _build_filters(
        book_id=book_id,
        testament=testament,
        row_type=row_type,
    )
    sql = (
        _SELECT_BASE.format(fts_table=fts_table, next_verse=NEXT_VERSE_SQL)
        + f" {filter_sql} ORDER BY bm25_score ASC LIMIT ?"
    )
    params: list[object] = [match_expr, *filter_params, fetch_limit]
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []


def _fuse(
    candidates: dict[int, _FusedCandidate],
    rows: list[sqlite3.Row],
    strategy: str,
) -> None:
    weight = _STRATEGY_WEIGHTS.get(strategy, 1.0)
    for rank, row in enumerate(rows, start=1):
        entry_id = int(row["id"])
        delta = weight / (_RRF_K + rank)
        cand = candidates.get(entry_id)
        if cand is None:
            cand = _FusedCandidate(
                row=row,
                rrf_score=delta,
                strategies=[strategy],
                best_snippet=str(row["hit_snippet"]),
            )
            candidates[entry_id] = cand
        else:
            cand.rrf_score += delta
            if strategy not in cand.strategies:
                cand.strategies.append(strategy)
            # Prefer phrase/exact snippet over trigram snippet
            if strategy in ("phrase", "exact") and cand.best_snippet.count("«") == 0:
                cand.best_snippet = str(row["hit_snippet"])


def search_entries(
    conn: sqlite3.Connection,
    *,
    query: str,
    mode: SearchMode = "auto",
    book_id: int | None = None,
    testament: Testament | None = None,
    row_type: RowType | None = None,
    offset: int = 0,
    limit: int = 20,
    include_raw: bool = False,
    include_formatting: bool = False,
) -> SearchResponse:
    """Execute multi-tier Tamil Bible search with RRF ranking."""
    norm_query = normalize_for_search(query)
    tokens = extract_search_tokens(query)
    stem_terms = expand_stem_terms(query) if tokens else []

    if not tokens:
        return SearchResponse(
            query=query,
            normalized_query=norm_query,
            stem_terms=[],
            mode_requested=mode,
            strategies_used=[],
            total_returned=0,
            offset=offset,
            limit=limit,
            has_more=False,
            hits=[],
        )

    candidates: dict[int, _FusedCandidate] = {}
    strategies_used: list[str] = []

    def _run_and_fuse(strategy: str, table: str, expr: str) -> None:
        rows = _run_fts(
            conn,
            fts_table=table,
            match_expr=expr,
            book_id=book_id,
            testament=testament,
            row_type=row_type,
            fetch_limit=_FETCH_LIMIT,
        )
        if rows:
            strategies_used.append(strategy)
            _fuse(candidates, rows, strategy)

    if mode in ("exact", "auto"):
        exact_expr = " AND ".join(escape_fts5_term(t) for t in tokens)
        _run_and_fuse("exact", "entries_fts_word", exact_expr)

    if mode == "phrase" or (mode == "auto" and len(tokens) >= 2):
        phrase_expr = escape_fts5_term(" ".join(tokens))
        _run_and_fuse("phrase", "entries_fts_word", phrase_expr)

    if mode in ("prefix", "auto"):
        prefix_parts = [f"{escape_fts5_term(t)}*" for t in tokens if len(t) >= 2]
        if prefix_parts:
            prefix_expr = " AND ".join(prefix_parts)
            _run_and_fuse("prefix", "entries_fts_word", prefix_expr)

    if mode in ("stem", "auto") and stem_terms:
        # For multi-word queries require at least one stem match per token via AND of OR groups
        token_groups: list[str] = []
        for tok in tokens:
            local_stems = expand_stem_terms(tok)
            if local_stems:
                group = " OR ".join(f"{escape_fts5_term(s)}*" for s in local_stems[:4])
                token_groups.append(f"({group})")
        if token_groups:
            stem_expr = " AND ".join(token_groups)
            _run_and_fuse("stem", "entries_fts_word", stem_expr)

        # Stems side by side, in query order, are a far stronger signal than stems
        # scattered through a verse: 'கடவுள் அன்பு' -> 'கடவுள் அன்பாய்'.
        if len(tokens) >= 2:
            roots = [min(expand_stem_terms(t) or [t], key=len) for t in tokens]
            adjacent_expr = " + ".join(f"{escape_fts5_term(r)}*" for r in roots)
            _run_and_fuse("stem_phrase", "entries_fts_word", adjacent_expr)

    # Trigram search catches internal substrings & sandhi variations (requires >= 3 chars)
    if mode == "trigram" or (mode == "auto" and len(candidates) < 30):
        tri_terms = [t for t in tokens if len(t) >= 3]
        if not tri_terms and stem_terms:
            tri_terms = [s for s in stem_terms if len(s) >= 3][:2]
        if tri_terms:
            tri_expr = " AND ".join(escape_fts5_term(t) for t in tri_terms)
            _run_and_fuse("trigram", "entries_fts_trigram", tri_expr)

    # Second-chance trigram fallback using shortest stemmed roots for tough Tamil inflections
    if mode == "auto" and not candidates and stem_terms:
        fallback_tri = [s for s in stem_terms if len(s) >= 3]
        if fallback_tri:
            tri_expr = " OR ".join(escape_fts5_term(s) for s in fallback_tri[:4])
            _run_and_fuse("trigram", "entries_fts_trigram", tri_expr)

    ranked = sorted(
        candidates.values(),
        key=lambda c: (-c.rrf_score, str(c.row["verse_id"]), str(c.row["row_type"])),
    )

    total_candidates = len(ranked)
    page = ranked[offset : offset + limit]
    has_more = total_candidates > offset + limit

    hits: list[SearchHit] = []
    for cand in page:
        row = cand.row
        abbr_ta = str(row["abbr_ta"])
        abbr_en = str(row["abbr_en"])
        ch = int(row["chapter"])
        vs = int(row["verse"])
        rt: RowType = row["row_type"]
        if rt == "T":
            ref_ta = heading_reference(abbr_ta, ch, row["next_verse"])
            ref_en = heading_reference(abbr_en, ch, row["next_verse"])
        else:
            ref_ta = f"{abbr_ta} {ch}:{vs}"
            ref_en = f"{abbr_en} {ch}:{vs}"
        snippet = cand.best_snippet.strip() or str(row["clean_txt"])

        hits.append(
            SearchHit(
                verse_id=str(row["verse_id"]),
                book_id=int(row["book_id"]),
                book_name_ta=str(row["name_ta"]),
                book_name_en=str(row["name_en"]),
                abbr_ta=abbr_ta,
                abbr_en=abbr_en,
                testament=row["testament"],
                chapter=ch,
                verse=vs,
                row_type=rt,
                reference_ta=ref_ta,
                reference_en=ref_en,
                text=str(row["clean_txt"]),
                snippet=snippet,
                score=round(cand.rrf_score * 100.0, 4),
                match_strategies=cand.strategies,
                raw_text=str(row["raw_txt"]) if include_raw else None,
                formatting=row_to_formatting(row) if include_formatting else None,
            )
        )

    return SearchResponse(
        query=query,
        normalized_query=norm_query,
        stem_terms=stem_terms,
        mode_requested=mode,
        strategies_used=strategies_used,
        total_returned=len(hits),
        offset=offset,
        limit=limit,
        has_more=has_more,
        hits=hits,
    )
