# Tamil Bible MCP Server (`tamil-bible-mcp`)

Production-ready **Model Context Protocol (MCP)** server exposing the 75-book **Tamil Catholic Bible** (*திருவிவிலியம் — பொது மொழிபெயர்ப்பு*) to Claude, ChatGPT, Cursor, and any MCP-compatible AI client.

Built strictly **read-only** over a normalized **SQLite + FTS5** database generated from your untouched MariaDB/phpMyAdmin `.sql` backup.

---

## Architecture Highlights

- **Source safety:** Your original `.sql` dump is opened strictly read-only (`rb`) during ETL and is **never** modified, moved, or overwritten.
- **Runtime database:** Read-only SQLite URI (`?mode=ro` + `PRAGMA query_only = ON` + memory-mapped reads). Zero external database service needed.
- **Clean + Raw dual representation:**
  - `text` returns clean, **NFC-normalized** Tamil (fixes decomposed vowel signs like `ே+ா → ோ` and strips inline dump markers `␢`, `⁽⁾`, `⒫`, `⒣`, `⒯`, `❮X-Y❯`, `§(...)`, `*`, `[a]`, `ZWNJ`).
  - Optional `include_raw=true` returns verbatim `raw_txt`.
  - Optional `include_formatting=true` returns structured poetry lines, paragraph breaks, heading parts, merged verse ranges, footnotes, and cross-references.
- **Merged-verse resolution:** The 185 `'Same as above'` placeholder rows link to their parent `canonical_verse_id` and are excluded from FTS5 search to keep results clean.
- **75-book canonical catalog:** Verified metadata for `01–39` Old Testament (OT), `40–48` Deuterocanonical/Greek additions (DC), and `49–75` New Testament (NT), with Tamil & English names, abbreviations, and aliases.
- **Multi-tier Tamil search (zero ML deps):**
  1. `exact` — FTS5 `unicode61 remove_diacritics 0` (preserves Tamil vowel signs & pulli)
  2. `phrase` — Exact multi-word Tamil phrase matching
  3. `prefix` — Prefix token expansion
  4. `stem` — Rule-based Tamil morphological suffix stemmer + sandhi stripping (e.g., `கடவுள்` ↔ `கடவுளின்`, `கடவுளுக்கு`, `கடவுளாகிய`; `இயேசு` ↔ `இயேசுவை`, `இயேசுவின்`)
  5. `trigram` — FTS5 character trigram index for agglutinative roots & substrings
  6. `auto` — **Reciprocal Rank Fusion (RRF)** combining all active tiers
- **Dual transports:**
  - **`stdio`** for Claude Desktop, Cursor, Antigravity, local agents (logs strictly to `stderr`)
  - **`streamable-http`** (`/mcp`) for ChatGPT & remote agents with Bearer API key auth, Host allowlist (DNS rebinding protection), CORS, sliding-window rate limiting, security headers, `/healthz`, and `/readyz`.

---

## Quick Start

### 1. Install dependencies with `uv`
```bash
uv sync --extra dev
```

### 2. Build the SQLite + FTS5 database (read-only ETL)
```bash
uv run tamil-bible-build-db \
  --sql-path "/path/to/t_mybibleview.sql" \
  --db-path data/tamil_bible.db
```

### 3. Run over `stdio` (Claude Desktop / local clients)
```bash
uv run tamil-bible-mcp --transport stdio --db-path data/tamil_bible.db
```

Claude Desktop `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "tamil-bible": {
      "command": "uv",
      "args": [
        "--directory", "/path/to/arulvakku_mcp",
        "run", "tamil-bible-mcp",
        "--transport", "stdio"
      ]
    }
  }
}
```

### 4. Run over Streamable HTTP (ChatGPT / remote clients)
```bash
export MCP_API_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export MCP_ALLOWED_HOSTS="127.0.0.1,localhost,your-domain.example"
uv run tamil-bible-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

Endpoints:
- `POST/GET/DELETE /mcp` — Streamable HTTP MCP endpoint (`Authorization: Bearer <MCP_API_KEY>`)
- `GET /healthz` — Liveness probe
- `GET /readyz` — Readiness probe (verifies DB connectivity & 75 books)

### 5. Docker
```bash
docker compose up --build -d
```

---

## MCP Surface

### Tools (all `readOnlyHint=true`, `idempotentHint=true`, `openWorldHint=false`)
| Tool | Description |
|---|---|
| `resolve_reference` | Parse Tamil/English/8-digit citations (`மத் 5:3-12`, `தொநூ 1:1`, `1 Cor 13:4-8`, `01001001`) |
| `get_verse` | Single verse with optional context, raw dump text, and formatting metadata |
| `get_passage` | Verse range / passage (automatically deduplicates merged `'Same as above'` rows) |
| `get_chapter` | Full chapter with section headings interleaved (paginated) |
| `search_bible` | Multi-tier Tamil search (`auto`, `exact`, `phrase`, `prefix`, `stem`, `trigram`) with filters |
| `list_books` | All 75 books (`OT`, `DC`, `NT`) with Tamil/English names & stats |
| `get_section_headings` | Browse or search pericope/section titles (`type='T'`) |
| `get_random_verse` | Random meaningful verse (optional testament/book filter) |
| `get_bible_stats` | Corpus counts, encoding info, normalization notes, search capabilities |

### Resources
- `bible://books`
- `bible://stats`
- `bible://book/{book_ref}/chapter/{chapter}`
- `bible://verse/{verse_id}`

### Prompts
- `study_passage`
- `topic_search_ta`

---

## Development & Verification

```bash
uv run pytest
uv run ruff check src tests
uv run mypy src
```
