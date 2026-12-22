---
description: Core engineering invariants, Tamil NLP rules, MCP safety standards, and verification commands for the Tamil Bible MCP Server (tamil-bible-mcp).
---

# Tamil Bible MCP Server — Project Rules

## Data Integrity & Read-Only Invariants
- **NEVER modify, move, delete, or overwrite the source SQL backup** (e.g., `t_mybibleview.sql` or any `*.sql` dump). Open source dumps strictly in binary read-only mode (`open(..., "rb")`).
- **Keep runtime database access strictly read-only**: always connect via `open_readonly_db()` (`file:<quoted_path>?mode=ro` + `PRAGMA query_only = ON`). Do not add write SQL statements outside `etl.py`.
- **Never commit generated or raw data files**: keep `*.sql`, `data/*.db*`, and `.env` out of version control (enforced by `.gitignore`).
- **Preserve `raw_txt` verbatim** alongside `clean_txt` and `search_txt`. Never apply `NFKC` normalization to `raw_txt` — it mutates editorial markers (`⁽`, `⁾`, `⒫`, `⒣`, `⒯`, `⒜`–`⒢`) across 13,178+ rows.

## Tamil Unicode & Search Rules
- **Always normalize to `NFC`** on both indexed text (`etl.py`) and incoming queries (`text_utils.py`). This prevents decomposed vowel mismatches such as `ே + ா` (`U+0BC7 U+0BBE`) vs `ோ` (`U+0BCB`) found in `19035027`.
- **Strip zero-width characters (`U+200B`, `U+200C`, `U+200D`, `U+FEFF`) and editorial markers** (`␢`, `⁽⁾`, `⒫`, `⒣`, `⒯`, `❮...❯`, `§(...)`, `[a]`, `*`, `†`) from `search_txt` so they never fuse with adjacent Tamil words.
- **Keep FTS5 `unicode61 remove_diacritics 0`** so Tamil combining vowel signs and pulli (`்`) are preserved during tokenization.
- **Exclude `'Same as above'` placeholder rows (`is_placeholder = 1`) from FTS5 indexes** so English placeholder strings never pollute Tamil search or BM25 IDF statistics. Resolve them to `canonical_verse_id` at read time in `service.py`.
- **Keep the Tamil stemmer conservative**: restore pulli (`்`) when stripping vowel-sign-initial suffixes (`கடவுளின்` → `கடவுள்`) and require at least 2 Tamil base letters so short words (`உன்`, `என்`, `நான்`) are not over-stemmed.

## Canonical Schema & Reference Rules
- The corpus is the **75-book Tamil Catholic Bible (*திருவிவிலியம் — பொது மொழிபெயர்ப்பு*)**: `01–39` OT, `40–48` DC/Greek additions, `49–75` NT.
- Remember **Sirach prologue is chapter `0`** (`44000000–44000035`) and `45006000` has `verse = 0` with `type = 'V'`; do not assume chapters or verses always start at `1`.
- Treat `(verse_id, row_type)` as the unique row key because `1,823` `verse_id` values have both a heading (`'T'`) and a verse (`'V'`).
- Use parameterized SQL queries exclusively (`?` placeholders) and quote FTS5 terms via `escape_fts5_term()`. Never interpolate user input into SQL or FTS5 `MATCH` expressions.

## Architecture & MCP Conventions
- Follow the layered architecture under `src/tamil_bible_mcp/`:
  - `config.py` → `models.py` → `text_utils.py` / `books_data.py` / `reference_parser.py` → `db.py` / `search.py` → `service.py` → `server.py` / `http_security.py` / `cli.py`
- Keep domain logic in `service.py` (transport-agnostic) and wire it into `server.py` as thin typed FastMCP handlers.
- Every MCP tool must:
  - Use strict Pydantic v2 return models (`models.py`) and `Annotated[..., Field(...)]` constraints (bounded `limit`, `max_length`, etc.).
  - Set `ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)`.
- **Log strictly to `stderr`** (`cli.py`). Never print debug output or banners to `stdout`, which corrupts `stdio` JSON-RPC framing.
- Use Python `>=3.11,<3.14` (pinned to `3.13` via `.python-version`). Do not break strict `mypy` or `ruff` checks.

## HTTP Security Standards
- For non-loopback `streamable-http` deployments, always require `MCP_API_KEY` (timing-safe `secrets.compare_digest`) and configure explicit `MCP_ALLOWED_HOSTS` (no wildcards in production).
- Keep rate limiting active **before** auth rejection on invalid/missing tokens (keyed by caller IP) so rotating bogus Bearer tokens cannot bypass throttling.
- Never expose `/healthz` or `/readyz` with sensitive configuration or secrets. Keep DB mounted read-only (`:ro`) in containers.

## HTML Documentation & Manual Standards
- Maintain the single, self-contained HTML manual at `docs/developer-guide-and-user-manual.html` covering both the **User Manual** and the **Developer Guide**.
- **Generate, never hand-edit stale counts or tool schemas**: regenerate the manual via `.venv/bin/python .agents/skills/update-html-docs/scripts/build_manual.py` whenever MCP tools, resources, prompts, `config.py` env vars, `search.py` weights, `books_data.py`, `formatters.py`, or `data/tamil_bible.db` change.
- **Self-contained & offline-safe**: zero external CDNs, fonts, or JS libraries. Use pure inline CSS + minimal vanilla JS, semantic HTML5, responsive layout, light/dark theme toggle, Tamil-capable font stack (`"Noto Sans Tamil", "Tamil Sangam MN", "Latha", system-ui, sans-serif`), accessible contrast (`WCAG AA`), and proper HTML escaping (`html.escape`) for every dynamic value.
- **Zero secrets in docs**: never embed real `MCP_API_KEY` values, private tokens, or raw SQL dump contents inside generated HTML.

## Required Verification After Changes
Run all three checks before finishing any code change:

```bash
.venv/bin/pytest -v && .venv/bin/ruff check src tests && .venv/bin/mypy src
```

If you change `etl.py`, `text_utils.py`, or `books_data.py`, rebuild `data/tamil_bible.db` first and confirm `PRAGMA integrity_check` passes and all `tests/test_database_and_service.py` assertions stay green.
