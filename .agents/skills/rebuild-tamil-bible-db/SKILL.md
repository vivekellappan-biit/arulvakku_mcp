---
name: rebuild-tamil-bible-db
description: >-
  Safely rebuild the read-only SQLite + FTS5 database (data/tamil_bible.db) from
  the untouched Tamil Bible SQL backup dump and verify row counts, NFC
  normalization, placeholder resolution, and FTS5 integrity. Use when the SQL
  source backup updates or when ETL, editorial marker parsing, or books metadata
  changes.
---

# Rebuild Tamil Bible SQLite Database

Rebuilds `data/tamil_bible.db` atomically while leaving the original `.sql` backup completely untouched.

## Safety Rules
- Never open, modify, move, or overwrite the source `.sql` file for writing.
- Confirm the source dump exists before running ETL.
- Keep `data/*.db` untracked in git.

## Steps

1. Run the idempotent read-only ETL builder:
   ```bash
   .venv/bin/tamil-bible-build-db \
     --sql-path "/path/to/t_mybibleview.sql" \
     --db-path data/tamil_bible.db
   ```
   (Replace `--sql-path` if the user specifies a different dump location.)

2. Inspect the JSON summary written to stdout and verify expected counts for the 75-book Tamil Catholic Bible dump:
   - `book_count`: `75`
   - `total_rows`: `38572`
   - `verse_rows`: `35588`
   - `heading_rows`: `2984`
   - `placeholder_rows_resolved`: `185`
   - `chapter_pairs`: `1340`
   - `unique_tamil_tokens`: ~`100011` (may change slightly if normalization rules are intentionally updated)

3. Run the database and service integration tests plus static checks:
   ```bash
   .venv/bin/pytest tests/test_database_and_service.py -v && .venv/bin/ruff check src tests && .venv/bin/mypy src
   ```

4. Spot-check read-only invariants if schema or ETL logic changed:
   - `PRAGMA integrity_check` passed inside `etl.py` before atomic `os.replace()`.
   - `19035027` contains composed NFC `விரும்புவோர்`.
   - `02031005` resolves `canonical_verse_id` to `02031004` and does **not** appear in `entries_fts_word` or `entries_fts_trigram`.
   - Sirach prologue (`44000000–44000035`) is accessible at chapter `0`.
