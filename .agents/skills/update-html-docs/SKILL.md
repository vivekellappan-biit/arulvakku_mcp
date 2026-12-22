---
name: update-html-docs
description: >-
  Generate or update the self-contained HTML Developer Guide and User Manual
  (docs/developer-guide-and-user-manual.html) directly from the live FastMCP
  tool/resource/prompt definitions, config.Settings, search constants, and
  read-only SQLite database. Use whenever MCP tools, schemas, env vars, search
  tuning, deployment steps, or database counts change, or when asked to produce
  or refresh project documentation in HTML format.
---

# Update HTML Developer Guide & User Manual

Generates a single offline-ready, beautifully formatted HTML document at
`docs/developer-guide-and-user-manual.html` directly from live code and DB
metadata so documentation never drifts from implementation.

## Quality Standards
- **Single self-contained HTML file**: inline CSS and vanilla JS only — no external CDNs, webfont fetches, or runtime dependencies.
- **Bilingual Tamil & English fidelity**: include a Tamil-ready font stack (`"Noto Sans Tamil", "Tamil Sangam MN", "Latha", system-ui, sans-serif`) and `utf-8` meta charset.
- **Both audiences covered completely**:
  - **User Manual**: quick start, client configs (Claude Desktop `stdio`, Cursor, MCP Inspector, ChatGPT/remote HTTP), citation syntax, Tamil search modes, live-introspected tools/resources/prompts with real sample responses, and searchable/filterable 75-book canonical table.
  - **Developer Guide**: architecture SVG diagram, layered module map, SQLite + FTS5 schema, ETL pipeline, Tamil Unicode/editorial markers/stemmer/RRF weights, live-introspected environment variables, HTTP security hardening, Docker Compose, testing/linting/typing workflow, troubleshooting FAQ, and contributor guide.
- **Security**: never embed real secrets, API keys, or dump credentials. Escape all dynamic strings with `html.escape()`.

## Steps

1. Confirm `data/tamil_bible.db` exists (if missing, run the `rebuild-tamil-bible-db` skill first).

2. Run the live documentation generator script:
   ```bash
   .venv/bin/python .agents/skills/update-html-docs/scripts/build_manual.py
   ```
   Pass `--output <path>` if a different destination file is requested.

3. Verify the generated HTML:
   - Confirm the script exited with `0` and reported expected counts (`75` books, `9` tools, `4` resources, `2` prompts, `38,572` rows).
   - Confirm zero external `http://`/`https://` `<script src>`, `<link href>` CDN imports, or hardcoded secrets exist inside `docs/developer-guide-and-user-manual.html`.
   - Open visually or verify with the browser subagent if layout/JS changes were made to [build_manual.py](./scripts/build_manual.py).

4. When updating template content in [build_manual.py](./scripts/build_manual.py), keep the existing project verification suite green:
   ```bash
   .venv/bin/pytest -v && .venv/bin/ruff check src tests && .venv/bin/mypy src
   ```
