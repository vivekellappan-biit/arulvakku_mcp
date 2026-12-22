# அருள்வாக்கு · Tamil Bible MCP Server

[![Python 3.11–3.13](https://img.shields.io/badge/python-3.11--3.13-3776ab?logo=python&logoColor=white)](https://www.python.org/)
[![MCP Read-Only](https://img.shields.io/badge/MCP-read--only-15803d)](https://modelcontextprotocol.io/)
[![SQLite FTS5](https://img.shields.io/badge/SQLite-FTS5%20%28unicode61%20%2B%20trigram%29-003b57?logo=sqlite&logoColor=white)](https://www.sqlite.org/fts5.html)
[![License: MIT](https://img.shields.io/badge/license-MIT-b45309)](pyproject.toml)

A fast, strictly **read-only** [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server for the 75-book **Tamil Catholic Bible** (*திருவிவிலியம் — பொது மொழிபெயர்ப்பு*). Works with **Claude Desktop**, **ChatGPT**, **Cursor**, and any MCP-compatible AI client.

> **Data privacy:** No SQL dumps or SQLite databases are included in this repository. Build `data/tamil_bible.db` locally from your own backup — `.gitignore` blocks `*.sql`, `*.db*`, `*.bak`, and `.env` from ever being committed.

---

## Highlights

- **75 canonical books** — `39` OT · `9` Deuterocanonical · `27` NT (`35,588` verses, `2,984` headings, `1,340` chapter pairs, including Sirach prologue ch. `0`).
- **Tamil-aware search (no ML deps)** — Fuses FTS5 `unicode61` (`remove_diacritics 0`), phrase, prefix, rule-based Tamil morphological/sandhi stemming, and character `trigram` via Reciprocal Rank Fusion.
- **Bilingual citation parser** — Accepts Tamil (`மத் 5:3-12`, `தொநூ 1:1`), English (`1 Cor 13:4-8`, `Psalm 23`), or 8-digit IDs (`01001001`).
- **Clean + raw text** — Returns NFC-normalized Tamil by default (with inline editorial markers stripped), compact structured JSON (`null` fields omitted), and optional `include_raw` / `include_formatting` flags.
- **Strictly read-only & hardened** — Source `.sql` opened read-only during ETL; runtime uses `?mode=ro` + `PRAGMA query_only = ON`. HTTP transport includes timing-safe Bearer auth, brute-force-safe IP rate limiting, Host allowlist, CORS, security headers, `/healthz`, and `/readyz`.

---

## Quick Start

### 1. Install
```bash
git clone https://github.com/vivekellappan-biit/arulvakku_mcp.git
cd arulvakku_mcp
uv sync --python 3.13 --extra dev
```

### 2. Build the local database (read-only ETL)
```bash
uv run tamil-bible-build-db \
  --sql-path "/path/to/t_mybibleview.sql" \
  --db-path data/tamil_bible.db
```

### 3. Run

**Option A — `stdio` (Claude Desktop / Cursor)**

Add to `~/Library/Application Support/Claude/claude_desktop_config.json` and restart Claude Desktop:
```json
{
  "mcpServers": {
    "tamil-bible": {
      "command": "/path/to/arulvakku_mcp/.venv/bin/tamil-bible-mcp",
      "args": [
        "--transport", "stdio",
        "--db-path", "/path/to/arulvakku_mcp/data/tamil_bible.db"
      ]
    }
  }
}
```

**Option B — Streamable HTTP (ChatGPT / remote clients)**
```bash
export MCP_API_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export MCP_ALLOWED_HOSTS="127.0.0.1,localhost,your-domain.example"
uv run tamil-bible-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

Endpoints: `POST/GET/DELETE /mcp` · `GET /healthz` · `GET /readyz`

**Option C — Docker Compose**
```bash
cp .env.example .env   # set MCP_API_KEY and MCP_ALLOWED_HOSTS
docker compose up --build -d
```

**Option D — Browser Inspector**
```bash
npx @modelcontextprotocol/inspector \
  .venv/bin/tamil-bible-mcp --transport stdio --db-path data/tamil_bible.db
```

---

## MCP Surface

### Tools (9 · all `readOnlyHint=true`, `idempotentHint=true`, `openWorldHint=false`)
| Tool | Purpose |
|---|---|
| `resolve_reference` | Parse Tamil, English, or 8-digit citations into canonical coordinates |
| `get_verse` | Fetch a single verse with optional context, raw text, and formatting metadata |
| `get_passage` | Fetch a verse range (auto-deduplicates merged `'Same as above'` rows) |
| `get_chapter` | Fetch a full chapter with section headings interleaved (paginated) |
| `search_bible` | Multi-tier Tamil search (`auto`, `exact`, `phrase`, `prefix`, `stem`, `trigram`) |
| `list_books` | List all 75 books (filterable by `OT`, `DC`, or `NT`) |
| `get_section_headings` | Browse or search pericope/section titles (`type='T'`) |
| `get_random_verse` | Return a random verse (optional book/testament filter) |
| `get_bible_stats` | Corpus counts, encoding info, normalization notes, and search capabilities |

### Resources & Prompts
- **Resources:** `bible://books` · `bible://stats` · `bible://book/{book_ref}/chapter/{chapter}` · `bible://verse/{verse_id}`
- **Prompts:** `study_passage` · `topic_search_ta`

---

## Documentation

Open the self-contained, offline HTML **Developer Guide & User Manual** directly in any browser (light/dark mode, `⌘K` quick search, 75-book filterable table, architecture diagram):

- [`docs/developer-guide-and-user-manual.html`](docs/developer-guide-and-user-manual.html)

Regenerate it anytime from live code & DB metadata:
```bash
.venv/bin/python .agents/skills/update-html-docs/scripts/build_manual.py
```

---

## Development

```bash
.venv/bin/pytest -v && .venv/bin/ruff check src tests && .venv/bin/mypy src
```

Project structure: `config.py` → `models.py` → `text_utils.py` / `books_data.py` / `reference_parser.py` → `db.py` / `search.py` → `service.py` → `formatters.py` / `http_security.py` / `server.py` / `cli.py` (+ `etl.py`).

Engineering invariants live in [`AGENTS.md`](AGENTS.md) with reusable workflows under [`.agents/skills/`](.agents/skills/).

## License

MIT
