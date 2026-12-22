---
name: tune-tamil-search
description: >-
  Adjust or debug Tamil Unicode normalization, editorial marker parsing,
  morphological suffix/sandhi stemming, FTS5 indexing, or Reciprocal Rank
  Fusion scoring in tamil-bible-mcp. Use when improving Tamil search recall,
  precision, ranking, or marker cleanup.
---

# Tune Tamil Search & Normalization

## Key Files
- `src/tamil_bible_mcp/text_utils.py` — `normalize_nfc`, `parse_editorial_text`, `normalize_for_search`, `stem_tamil_word`, `expand_stem_terms`, `escape_fts5_term`.
- `src/tamil_bible_mcp/search.py` — Multi-tier FTS5 queries (`exact`, `phrase`, `prefix`, `stem`, `trigram`), `_STRATEGY_WEIGHTS`, `_RRF_K`.
- `src/tamil_bible_mcp/etl.py` — FTS5 virtual table definitions (`unicode61 remove_diacritics 0` and `trigram`).

## Steps

1. **Preserve invariants before editing**:
   - Keep `raw_txt` untouched (no `NFKC` on `raw_txt`).
   - Keep `remove_diacritics 0` on `entries_fts_word`.
   - Exclude `is_placeholder = 1` from both FTS5 tables.
   - Apply the same `normalize_for_search()` function to both indexed text and queries.

2. **Make targeted changes**:
   - **Marker/normalization changes** → update `text_utils.py` and add unit tests in `tests/test_tamil_nlp.py`.
   - **Stemmer rules** → keep `_SUFFIX_RULES` ordered longest-first, restore `PULLI` (`\u0bcd`) for vowel-sign-initial suffixes (`கடவுளின்` → `கடவுள்`), and guard against stripping bases shorter than 2 Tamil syllable bases.
   - **Ranking / fusion tweaks** → adjust `_STRATEGY_WEIGHTS` or `_RRF_K` in `search.py` without changing external response schemas (`SearchResponse` / `SearchHit`).

3. **Rebuild the DB if `text_utils.py` or `etl.py` changed** (indexing changes do not take effect until rebuilt):
   Use the `rebuild-tamil-bible-db` skill or run:
   ```bash
   .venv/bin/tamil-bible-build-db \
     --sql-path "/path/to/t_mybibleview.sql" \
     --db-path data/tamil_bible.db
   ```

4. **Check Tamil regression cases**:
   - NFC fix: `19035027` matches `விரும்புவோர்`.
   - Inflection recall: `கடவுள்`, `கடவுளின்`, `இயேசு`, `இயேசுவை`, `இயேசுவைக்`, `அன்பு`.
   - Phrase match: `தொடக்கத்தில் கடவுள்` includes `01001001`.
   - Zero placeholder leakage: `Same as above` returns `0` hits.
   - Long-verse safety: `42004017` (`4,984` chars) parses cleanly with zero marker bleed.
   - Testament/book/type filtering (`OT`, `DC`, `NT`, `V`, `T`) stays accurate.

5. **Run full verification**:
   ```bash
   .venv/bin/pytest -v && .venv/bin/ruff check src tests && .venv/bin/mypy src
   ```
