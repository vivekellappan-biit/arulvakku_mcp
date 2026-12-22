#!/usr/bin/env python3
"""Generate a publication-grade, self-contained HTML Developer Guide & User Manual.

Introspects live FastMCP tools/resources/prompts, config.Settings, search weights,
and the read-only SQLite + FTS5 database so documentation never drifts.

Usage:
    .venv/bin/python .agents/skills/update-html-docs/scripts/build_manual.py
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import html
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tamil_bible_mcp import __version__
from tamil_bible_mcp.config import Settings
from tamil_bible_mcp.formatters import (
    build_tool_result,
    format_search_response,
    format_verse_response,
)
from tamil_bible_mcp.search import _RRF_K, _STRATEGY_WEIGHTS
from tamil_bible_mcp.server import create_mcp_server
from tamil_bible_mcp.service import TamilBibleService
from tamil_bible_mcp.text_utils import _SUFFIX_RULES


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _format_mib(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.2f} MiB"


def _schema_type(prop: dict[str, Any]) -> str:
    if "enum" in prop:
        return " | ".join(f'"{v}"' for v in prop["enum"])
    if "anyOf" in prop:
        parts = []
        for sub in prop["anyOf"]:
            t = sub.get("type")
            if t == "null":
                parts.append("null")
            elif "enum" in sub:
                parts.append(" | ".join(f'"{v}"' for v in sub["enum"]))
            else:
                parts.append(str(t or "any"))
        return " | ".join(dict.fromkeys(parts))
    return str(prop.get("type", "any"))


def _constraints(prop: dict[str, Any]) -> str:
    notes: list[str] = []
    for k, label in (
        ("minLength", "minLen"),
        ("maxLength", "maxLen"),
        ("minimum", "min"),
        ("maximum", "max"),
    ):
        if k in prop:
            notes.append(f"{label} {prop[k]}")
    return " · ".join(notes) if notes else "—"


def _render_code_block(code: str, lang: str = "bash", label: str | None = None) -> str:
    title = label or lang
    return (
        f'<div class="code-wrap">'
        f'<div class="code-head"><span class="code-lang">{esc(title)}</span>'
        f'<button class="copy-btn" type="button" data-action="copy-code" '
        f'aria-label="Copy {esc(title)} snippet">Copy</button></div>'
        f'<pre><code>{esc(code)}</code></pre></div>'
    )


def _render_tools_html(tools: list[Any]) -> str:
    cards: list[str] = []
    for idx, tool in enumerate(tools):
        schema = tool.inputSchema or {}
        props: dict[str, Any] = schema.get("properties", {})
        required = set(schema.get("required", []))

        rows: list[str] = []
        for pname, pmeta in props.items():
            req_badge = (
                '<span class="pill pill-req">required</span>'
                if pname in required
                else '<span class="pill pill-opt">optional</span>'
            )
            default_str = (
                json.dumps(pmeta["default"], ensure_ascii=False)
                if pname not in required and "default" in pmeta
                else "—"
            )
            rows.append(
                f"<tr>"
                f'<td class="param-name"><code>{esc(pname)}</code> {req_badge}</td>'
                f'<td><code class="type-code">{esc(_schema_type(pmeta))}</code></td>'
                f'<td><code class="muted-code">{esc(default_str)}</code></td>'
                f'<td class="bounds-cell">{esc(_constraints(pmeta))}</td>'
                f'<td class="desc-cell">{esc(pmeta.get("description", ""))}</td>'
                f"</tr>"
            )

        param_table = (
            '<div class="table-wrap"><table class="param-table"><thead><tr>'
            "<th>Parameter</th><th>Type</th><th>Default</th><th>Bounds</th><th>Description</th>"
            "</tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table></div>"
            if rows
            else '<p class="muted">No input parameters required.</p>'
        )

        ann = tool.annotations
        badges = ""
        if ann is not None:
            if ann.readOnlyHint:
                badges += '<span class="pill pill-ok">read-only</span>'
            if ann.idempotentHint:
                badges += '<span class="pill pill-info">idempotent</span>'
            if ann.destructiveHint is False:
                badges += '<span class="pill pill-neutral">safe</span>'

        out_schema_json = (
            json.dumps(tool.outputSchema, ensure_ascii=False, indent=2)
            if tool.outputSchema
            else "{}"
        )
        open_attr = " open" if idx < 2 else ""
        search_text = f"{tool.name} {tool.title or ''} {tool.description or ''} {' '.join(props)}".lower()
        cards.append(
            f'<details class="tool-accordion" id="tool-{esc(tool.name)}" '
            f'data-tool-search="{esc(search_text)}"{open_attr}>'
            f'<summary class="tool-summary">'
            f'<div class="tool-summary-main">'
            f'<span class="tool-chevron" aria-hidden="true">›</span>'
            f'<code class="tool-name">{esc(tool.name)}</code>'
            f'<span class="tool-subtitle">{esc(tool.title or "")}</span>'
            f"</div>"
            f'<div class="pill-row">{badges}</div>'
            f"</summary>"
            f'<div class="tool-body">'
            f'<p class="tool-desc">{esc(tool.description or "")}</p>'
            f'<div class="subhead">Parameters</div>'
            f"{param_table}"
            f'<details class="inner-schema">'
            f'<summary>JSON <code>outputSchema</code> (strict Pydantic contract)</summary>'
            f"{_render_code_block(out_schema_json, 'json', 'outputSchema')}"
            f"</details>"
            f"</div>"
            f"</details>"
        )
    return "\n".join(cards)


def _render_books_rows(books: list[Any]) -> str:
    rows: list[str] = []
    for b in books:
        ch_label = f"{b.chapter_count} + ch 0" if b.has_prologue_chapter else str(b.chapter_count)
        aliases_str = ", ".join(b.aliases)
        search_blob = (
            f"{b.book_id:02d} {b.code} {b.name_ta} {b.name_en} "
            f"{b.abbr_ta} {b.abbr_en} {b.testament} {aliases_str}"
        ).lower()
        rows.append(
            f'<tr data-testament="{esc(b.testament)}" data-search="{esc(search_blob)}">'
            f'<td class="mono muted">{b.book_id:02d}</td>'
            f'<td><code class="code-chip">{esc(b.code)}</code></td>'
            f'<td class="ta book-ta">{esc(b.name_ta)}</td>'
            f'<td class="book-en">{esc(b.name_en)}</td>'
            f'<td class="ta"><code>{esc(b.abbr_ta)}</code></td>'
            f'<td><code>{esc(b.abbr_en)}</code></td>'
            f'<td><span class="pill pill-t-{esc(b.testament.lower())}">{esc(b.testament)}</span></td>'
            f'<td class="num">{esc(ch_label)}</td>'
            f'<td class="num">{b.verse_count:,}</td>'
            f'<td class="num">{b.heading_count:,}</td>'
            f"</tr>"
        )
    return "\n".join(rows)


def _render_env_rows() -> str:
    rows: list[str] = []
    for name, field_info in Settings.model_fields.items():
        env_name = name.upper()
        default = field_info.default
        if isinstance(default, Path):
            def_str = str(default)
        elif default == "":
            def_str = '""'
        else:
            def_str = str(default)
        ann_str = str(field_info.annotation).replace("typing.", "")
        rows.append(
            f"<tr>"
            f'<td><code class="env-key">{esc(env_name)}</code></td>'
            f'<td><code class="type-code">{esc(ann_str)}</code></td>'
            f'<td><code class="muted-code">{esc(def_str)}</code></td>'
            f'<td>{esc(field_info.description or "")}</td>'
            f"</tr>"
        )
    return "\n".join(rows)


def _render_architecture_svg() -> str:
    return """
<svg viewBox="0 0 960 300" class="arch-svg" role="img" aria-label="Layered architecture diagram of Tamil Bible MCP Server">
  <defs>
    <marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
      <path d="M 0 1.2 L 9.5 5 L 0 8.8 z" class="svg-arrow"/>
    </marker>
    <filter id="cardShadow" x="-6%" y="-6%" width="112%" height="118%">
      <feDropShadow dx="0" dy="2" stdDeviation="3" flood-opacity="0.06"/>
    </filter>
  </defs>

  <!-- Tier Labels -->
  <text x="92" y="24" text-anchor="middle" class="svg-tier">CLIENTS</text>
  <text x="292" y="24" text-anchor="middle" class="svg-tier">TRANSPORT &amp; EDGE</text>
  <text x="494" y="24" text-anchor="middle" class="svg-tier">PROTOCOL</text>
  <text x="684" y="24" text-anchor="middle" class="svg-tier">DOMAIN &amp; NLP</text>
  <text x="862" y="24" text-anchor="middle" class="svg-tier">STORAGE</text>

  <!-- Column 1: Clients -->
  <g filter="url(#cardShadow)">
    <rect x="18" y="48" width="148" height="82" rx="12" class="svg-node svg-client"/>
    <text x="92" y="80" text-anchor="middle" class="svg-title">Local Agents</text>
    <text x="92" y="100" text-anchor="middle" class="svg-sub">Claude Desktop</text>
    <text x="92" y="116" text-anchor="middle" class="svg-sub">Cursor · Inspector</text>

    <rect x="18" y="164" width="148" height="82" rx="12" class="svg-node svg-client"/>
    <text x="92" y="196" text-anchor="middle" class="svg-title">Remote Agents</text>
    <text x="92" y="216" text-anchor="middle" class="svg-sub">ChatGPT · Custom</text>
    <text x="92" y="232" text-anchor="middle" class="svg-sub">HTTP MCP Clients</text>
  </g>

  <!-- Column 2: Transports -->
  <g filter="url(#cardShadow)">
    <rect x="208" y="48" width="168" height="82" rx="12" class="svg-node svg-edge"/>
    <text x="292" y="79" text-anchor="middle" class="svg-title">stdio Transport</text>
    <text x="292" y="99" text-anchor="middle" class="svg-sub">JSON-RPC on stdout</text>
    <text x="292" y="115" text-anchor="middle" class="svg-sub">Logs strictly → stderr</text>

    <rect x="208" y="164" width="168" height="82" rx="12" class="svg-node svg-sec"/>
    <text x="292" y="192" text-anchor="middle" class="svg-title">Streamable HTTP</text>
    <text x="292" y="210" text-anchor="middle" class="svg-sub">Host Check · IP Rate Limit</text>
    <text x="292" y="226" text-anchor="middle" class="svg-sub">Bearer Auth · /healthz</text>
  </g>

  <!-- Column 3: FastMCP -->
  <g filter="url(#cardShadow)">
    <rect x="416" y="74" width="156" height="146" rx="12" class="svg-node svg-mcp"/>
    <text x="494" y="108" text-anchor="middle" class="svg-title">FastMCP Server</text>
    <text x="494" y="129" text-anchor="middle" class="svg-sub">server.py · formatters.py</text>
    <line x1="436" y1="142" x2="552" y2="142" class="svg-div"/>
    <text x="494" y="162" text-anchor="middle" class="svg-sub">9 Read-Only Tools</text>
    <text x="494" y="180" text-anchor="middle" class="svg-sub">4 Resources · 2 Prompts</text>
    <text x="494" y="198" text-anchor="middle" class="svg-sub">Compact CallToolResult</text>
  </g>

  <!-- Column 4: Domain & Search -->
  <g filter="url(#cardShadow)">
    <rect x="610" y="48" width="148" height="88" rx="12" class="svg-node svg-core"/>
    <text x="684" y="78" text-anchor="middle" class="svg-title">Domain Service</text>
    <text x="684" y="98" text-anchor="middle" class="svg-sub">service.py · models.py</text>
    <text x="684" y="116" text-anchor="middle" class="svg-sub">reference_parser.py</text>

    <rect x="610" y="158" width="148" height="88" rx="12" class="svg-node svg-core"/>
    <text x="684" y="188" text-anchor="middle" class="svg-title">Tamil Search</text>
    <text x="684" y="208" text-anchor="middle" class="svg-sub">search.py · text_utils.py</text>
    <text x="684" y="226" text-anchor="middle" class="svg-sub">NFC · Stem · RRF Fusion</text>
  </g>

  <!-- Column 5: Storage -->
  <g filter="url(#cardShadow)">
    <rect x="794" y="54" width="146" height="114" rx="12" class="svg-node svg-db"/>
    <text x="867" y="88" text-anchor="middle" class="svg-title">SQLite + FTS5</text>
    <text x="867" y="108" text-anchor="middle" class="svg-sub">?mode=ro · mmap 64 MiB</text>
    <text x="867" y="126" text-anchor="middle" class="svg-sub">unicode61 + trigram</text>
    <text x="867" y="144" text-anchor="middle" class="svg-sub">75 books · 38,572 rows</text>

    <rect x="794" y="190" width="146" height="58" rx="12" class="svg-node svg-src"/>
    <text x="867" y="216" text-anchor="middle" class="svg-title">Original .sql</text>
    <text x="867" y="234" text-anchor="middle" class="svg-sub">ETL read-only (untouched)</text>
  </g>

  <!-- Connectors -->
  <path d="M 166 89 L 206 89" class="svg-line" marker-end="url(#arr)"/>
  <path d="M 166 205 L 206 205" class="svg-line" marker-end="url(#arr)"/>
  <path d="M 376 89 C 396 89, 396 126, 414 126" class="svg-line" marker-end="url(#arr)"/>
  <path d="M 376 205 C 396 205, 396 168, 414 168" class="svg-line" marker-end="url(#arr)"/>
  <path d="M 572 126 C 592 126, 592 92, 608 92" class="svg-line" marker-end="url(#arr)"/>
  <path d="M 572 168 C 592 168, 592 202, 608 202" class="svg-line" marker-end="url(#arr)"/>
  <path d="M 758 92 L 792 100" class="svg-line" marker-end="url(#arr)"/>
  <path d="M 758 202 C 776 202, 776 138, 792 132" class="svg-line" marker-end="url(#arr)"/>
  <path d="M 867 190 L 867 170" class="svg-line svg-dash" marker-end="url(#arr)"/>
  <text x="880" y="183" class="svg-micro">ETL</text>

  <!-- Footer legend -->
  <text x="480" y="284" text-anchor="middle" class="svg-tier">
    SOLID = RUNTIME READ-ONLY PATH   ·   DASHED = OFFLINE IDEMPOTENT ETL BUILD
  </text>
</svg>
"""


async def generate_html(db_path: Path, output_path: Path) -> dict[str, Any]:
    cfg = Settings(tamil_bible_db_path=db_path)
    mcp = create_mcp_server(cfg)

    tools = await mcp.list_tools()
    resources = await mcp.list_resources()
    resource_templates = await mcp.list_resource_templates()
    prompts = await mcp.list_prompts()

    svc = TamilBibleService(db_path)
    try:
        stats = svc.get_stats()
        books_resp = svc.list_books()
        sample_verse = svc.get_verse("யோவா 3:16")
        sample_verse_fmt = svc.get_verse("தொநூ 1:27", include_raw=True, include_formatting=True)
        sample_search = svc.search("கடவுள்", mode="auto", limit=4)
        sample_placeholder = svc.get_verse("02031005")
    finally:
        svc.close()

    sample_verse_result = build_tool_result(sample_verse, format_verse_response(sample_verse))
    sample_verse_text = format_verse_response(sample_verse)
    sample_verse_payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": sample_verse_result.model_dump(mode="json", exclude_none=True),
        },
        ensure_ascii=False,
        indent=2,
    )
    sample_fmt_json = json.dumps(
        sample_verse_fmt.model_dump(mode="json", exclude_none=True),
        ensure_ascii=False,
        indent=2,
    )
    poetry_lines_html = "".join(
        f'<div class="poetry-line">{esc(line)}</div>'
        for line in (sample_verse_fmt.verse.formatting.poetry_lines if sample_verse_fmt.verse.formatting else [])
    )
    sample_search_text = format_search_response(sample_search)
    generated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")

    # Build quick-search palette index (sections + tools + env vars + 75 books)
    palette_items: list[dict[str, str]] = [
        {"group": "Sections", "label": "Overview & Corpus Facts", "href": "#overview", "hint": "Stats & guarantees"},
        {"group": "Sections", "label": "Testament Breakdown", "href": "#testaments", "hint": "OT / DC / NT"},
        {"group": "User Manual", "label": "Connect AI Clients", "href": "#user-quickstart", "hint": "Claude, HTTP, Docker"},
        {"group": "User Manual", "label": "Citation Syntax Guide", "href": "#citations", "hint": "Tamil, English, IDs"},
        {"group": "User Manual", "label": "Tamil Search Modes", "href": "#tamil-search-guide", "hint": "RRF, stem, trigram"},
        {"group": "User Manual", "label": "Resources & Prompts", "href": "#resources-prompts", "hint": "bible:// URIs"},
        {"group": "User Manual", "label": "75-Book Reference", "href": "#books-catalog", "hint": "Filter OT/DC/NT"},
        {"group": "Developer Guide", "label": "Architecture & Modules", "href": "#dev-architecture", "hint": "SVG diagram"},
        {"group": "Developer Guide", "label": "SQLite & FTS5 Schema", "href": "#dev-schema", "hint": "Tables & indexes"},
        {"group": "Developer Guide", "label": "ETL & Editorial Markers", "href": "#dev-etl", "hint": "NFC & markers"},
        {"group": "Developer Guide", "label": "Environment Variables", "href": "#dev-config", "hint": "config.Settings"},
        {"group": "Developer Guide", "label": "HTTP Security & Docker", "href": "#dev-security", "hint": "Auth, rate limit"},
        {"group": "Developer Guide", "label": "Testing & Project Skills", "href": "#dev-testing", "hint": "pytest, ruff, mypy"},
        {"group": "Developer Guide", "label": "Troubleshooting FAQ", "href": "#faq", "hint": "Common issues"},
    ]
    for t in tools:
        palette_items.append(
            {
                "group": "MCP Tools",
                "label": t.name,
                "href": f"#tool-{t.name}",
                "hint": (t.title or "")[:50],
            }
        )
    for b in books_resp.books:
        palette_items.append(
            {
                "group": "Books",
                "label": f"{b.book_id:02d}. {b.name_ta} — {b.name_en}",
                "href": "#books-catalog",
                "hint": f"{b.abbr_ta} · {b.abbr_en} · {b.testament}",
                "filter": b.code,
            }
        )
    palette_json = json.dumps(palette_items, ensure_ascii=False).replace("</", "<\\/")

    testament_rows = "".join(
        f"<tr>"
        f'<td><span class="pill pill-t-{esc(t.testament.lower())}">{esc(t.testament)}</span></td>'
        f"<td><strong>{esc(t.label_en)}</strong></td>"
        f'<td class="ta">{esc(t.label_ta)}</td>'
        f'<td class="num">{t.book_count}</td>'
        f'<td class="num">{t.chapter_count:,}</td>'
        f'<td class="num">{t.verse_count:,}</td>'
        f'<td class="num">{t.heading_count:,}</td>'
        f"</tr>"
        for t in stats.testaments
    )

    total_bar = max(stats.verse_rows, 1)
    testament_bars = "".join(
        f'<div class="dist-item">'
        f'<div class="dist-meta"><span><span class="pill pill-t-{esc(t.testament.lower())}">{esc(t.testament)}</span> '
        f'<strong>{esc(t.label_en)}</strong> <span class="muted ta">· {esc(t.label_ta)}</span></span>'
        f'<span class="mono muted">{t.verse_count:,} verses ({t.verse_count * 100 / total_bar:.1f}%)</span></div>'
        f'<div class="dist-track"><div class="dist-fill fill-{esc(t.testament.lower())}" '
        f'style="width:{t.verse_count * 100 / total_bar:.1f}%"></div></div>'
        f"</div>"
        for t in stats.testaments
    )

    strategy_rows = "".join(
        f"<tr><td><code>{esc(name)}</code></td>"
        f'<td class="num"><span class="weight-pill">{weight:.2f}×</span></td>'
        f"<td>{esc(desc)}</td></tr>"
        for name, weight, desc in [
            ("phrase", _STRATEGY_WEIGHTS["phrase"], "Exact contiguous Tamil phrase match in entries_fts_word."),
            ("exact", _STRATEGY_WEIGHTS["exact"], "All tokens match via FTS5 unicode61 with remove_diacritics=0."),
            ("prefix", _STRATEGY_WEIGHTS["prefix"], "Token prefix expansion for inflected endings (e.g. கடவுள்*)."),
            ("stem", _STRATEGY_WEIGHTS["stem"], "Rule-based Tamil suffix/sandhi stemmer restoring pulli (்)."),
            ("trigram", _STRATEGY_WEIGHTS["trigram"], "Character trigram index catching agglutinative substrings."),
        ]
    )

    resource_rows = "".join(
        f"<tr><td><code class='code-chip'>{esc(r.uri)}</code></td><td>{esc(r.title or r.name)}</td>"
        f"<td><code>{esc(r.mimeType or 'application/json')}</code></td>"
        f"<td>{esc(r.description or '')}</td></tr>"
        for r in resources
    ) + "".join(
        f"<tr><td><code class='code-chip'>{esc(rt.uriTemplate)}</code></td><td>{esc(rt.title or rt.name)}</td>"
        f"<td><code>{esc(rt.mimeType or 'application/json')}</code></td>"
        f"<td>{esc(rt.description or '')}</td></tr>"
        for rt in resource_templates
    )

    prompt_rows = "".join(
        f"<tr><td><code class='code-chip'>{esc(p.name)}</code></td><td>{esc(p.title or '')}</td>"
        f"<td><code>{esc(', '.join(a.name for a in (p.arguments or [])) or '—')}</code></td>"
        f"<td>{esc(p.description or '')}</td></tr>"
        for p in prompts
    )

    claude_cfg = json.dumps(
        {
            "mcpServers": {
                "tamil-bible": {
                    "command": "/path/to/arulvakku_mcp/.venv/bin/tamil-bible-mcp",
                    "args": [
                        "--transport",
                        "stdio",
                        "--db-path",
                        "/path/to/arulvakku_mcp/data/tamil_bible.db",
                    ],
                }
            }
        },
        indent=2,
    )

    curl_smoke = """curl -sS -X POST http://127.0.0.1:8000/mcp \\
  -H "Content-Type: application/json" \\
  -H "Accept: application/json, text/event-stream" \\
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
      "name": "get_verse",
      "arguments": { "reference": "யோவா 3:16" }
    }
  }'"""

    http_cmd = """# Local development (trusted 127.0.0.1)
.venv/bin/tamil-bible-mcp --transport streamable-http --host 127.0.0.1 --port 8000

# Production / remote clients (always set API key + explicit Host allowlist)
export MCP_API_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export MCP_ALLOWED_HOSTS="127.0.0.1,localhost,bible-mcp.yourdomain.example"
.venv/bin/tamil-bible-mcp --transport streamable-http --host 127.0.0.1 --port 8000"""

    inspector_cmd = """npx @modelcontextprotocol/inspector \\
  .venv/bin/tamil-bible-mcp \\
  --transport stdio \\
  --db-path data/tamil_bible.db"""

    docker_cmd = """cp .env.example .env
# Edit .env: set MCP_API_KEY and MCP_ALLOWED_HOSTS
docker compose up --build -d

# Verify liveness & readiness
curl -sf http://127.0.0.1:8000/healthz
curl -sf http://127.0.0.1:8000/readyz"""

    curl_auth = """# 1. Health & readiness probes (exempt from auth)
curl -sf http://127.0.0.1:8000/healthz
curl -sf http://127.0.0.1:8000/readyz

# 2. Unauthenticated call MUST return 401
curl -i -X POST http://127.0.0.1:8000/mcp \\
  -H "Content-Type: application/json" \\
  -H "Accept: application/json, text/event-stream" \\
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

# 3. Unknown Host header MUST return 403 (DNS rebinding guard)
curl -i http://127.0.0.1:8000/healthz -H "Host: attacker.example\""""

    script_body = f"""
(function() {{
  const saved = localStorage.getItem('tb-theme');
  const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  const theme = saved || (prefersDark ? 'dark' : 'light');
  document.documentElement.dataset.theme = theme;
  updateThemeLabel(theme);

  const navLinks = Array.from(document.querySelectorAll('.nav-link, .rail-link'));
  const sections = Array.from(document.querySelectorAll('main section[id]'));
  const obs = new IntersectionObserver(entries => {{
    for (const e of entries) {{
      if (e.isIntersecting) {{
        const target = '#' + e.target.id;
        navLinks.forEach(l => l.classList.toggle('active', l.getAttribute('href') === target));
      }}
    }}
  }}, {{ rootMargin: '-18% 0px -72% 0px' }});
  sections.forEach(s => obs.observe(s));

  const bar = document.getElementById('progressBar');
  window.addEventListener('scroll', () => {{
    const doc = document.documentElement;
    const max = doc.scrollHeight - doc.clientHeight;
    bar.style.width = max > 0 ? Math.min(100, (window.scrollY / max) * 100) + '%' : '0%';
  }}, {{ passive: true }});

  document.querySelectorAll('.sidebar .nav-link').forEach(a => {{
    a.addEventListener('click', () => document.getElementById('sidebar').classList.remove('open'));
  }});

  window.addEventListener('keydown', e => {{
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {{
      e.preventDefault();
      openPalette();
    }} else if (e.key === 'Escape' && document.getElementById('paletteBackdrop').classList.contains('open')) {{
      closePalette();
    }}
  }});

  // Delegated click handlers (zero inline on* attributes for strict CSP)
  document.addEventListener('click', e => {{
    const bd = document.getElementById('paletteBackdrop');
    if (e.target === bd) {{
      closePalette();
      return;
    }}
    const target = e.target.closest('[data-action], [data-tab-btn], [data-filter], .palette-item');
    if (!target) return;
    if (target.classList.contains('palette-item')) {{
      handlePalettePick(Number(target.dataset.idx));
      return;
    }}
    if (target.dataset.tabBtn) {{
      switchTab(target, target.dataset.tabGroup, target.dataset.tabBtn);
      return;
    }}
    if (target.dataset.filter) {{
      filterBooks(target.dataset.filter, target);
      return;
    }}
    switch (target.dataset.action) {{
      case 'copy-code': copyCode(target); break;
      case 'copy-anchor': copyAnchor(target.dataset.anchor); break;
      case 'toggle-sidebar': toggleSidebar(); break;
      case 'toggle-theme': toggleTheme(); break;
      case 'open-palette': openPalette(); break;
      case 'close-palette': closePalette(); break;
      case 'print': window.print(); break;
      case 'expand-tools': setAllTools(true); break;
      case 'collapse-tools': setAllTools(false); break;
    }}
  }});

  const toolSearchEl = document.getElementById('toolSearch');
  if (toolSearchEl) toolSearchEl.addEventListener('input', () => filterTools(toolSearchEl.value));
  const bookSearchEl = document.getElementById('bookSearch');
  if (bookSearchEl) bookSearchEl.addEventListener('input', applyBookFilters);
  const paletteInputEl = document.getElementById('paletteInput');
  if (paletteInputEl) paletteInputEl.addEventListener('input', () => renderPalette(paletteInputEl.value));
}})();

function updateThemeLabel(t) {{
  const btn = document.getElementById('themeBtn');
  if (btn) btn.textContent = t === 'dark' ? '☀️ Light' : '🌙 Dark';
}}

function toggleTheme() {{
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('tb-theme', next);
  updateThemeLabel(next);
}}

function toggleSidebar() {{
  document.getElementById('sidebar').classList.toggle('open');
}}

function showToast(msg) {{
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.remove('show'), 1600);
}}

function copyCode(btn) {{
  const code = btn.closest('.code-wrap').querySelector('code').textContent;
  navigator.clipboard.writeText(code).then(() => {{
    const prev = btn.textContent;
    btn.textContent = 'Copied';
    btn.classList.add('copied');
    setTimeout(() => {{ btn.textContent = prev; btn.classList.remove('copied'); }}, 1300);
    showToast('Snippet copied to clipboard');
  }});
}}

function copyAnchor(id) {{
  const url = window.location.href.split('#')[0] + '#' + id;
  navigator.clipboard.writeText(url).then(() => showToast('Section link copied'));
}}

function switchTab(btn, group, name) {{
  const root = document.querySelector('.tabs[data-tabgroup="' + group + '"]');
  root.querySelectorAll('.tab-btn').forEach(b => {{
    const on = b === btn;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  }});
  root.querySelectorAll('.tab-panel').forEach(p => {{
    p.classList.toggle('active', p.dataset.tab === name);
  }});
}}

function setAllTools(openState) {{
  document.querySelectorAll('.tool-accordion').forEach(d => {{ d.open = openState; }});
}}

function filterTools(q) {{
  const term = (q || '').trim().toLowerCase();
  document.querySelectorAll('.tool-accordion').forEach(d => {{
    const match = !term || (d.dataset.toolSearch || '').includes(term);
    d.style.display = match ? '' : 'none';
    if (term && match) d.open = true;
  }});
}}

let activeTestament = 'ALL';
function filterBooks(t, btn) {{
  activeTestament = t;
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.toggle('active', b === btn));
  applyBookFilters();
}}

function applyBookFilters() {{
  const q = (document.getElementById('bookSearch').value || '').trim().toLowerCase();
  const rows = document.querySelectorAll('#booksTable tbody tr');
  let shown = 0;
  rows.forEach(r => {{
    const matchT = activeTestament === 'ALL' || r.dataset.testament === activeTestament;
    const matchQ = !q || (r.dataset.search || '').includes(q);
    const vis = matchT && matchQ;
    r.style.display = vis ? '' : 'none';
    if (vis) shown++;
  }});
  document.getElementById('bookCountNote').textContent = `Showing ${{shown}} of ${{rows.length}} books.`;
}}

/* Command Palette (pure DOM APIs, zero innerHTML) */
const PALETTE_ITEMS = JSON.parse(document.getElementById('palette-data').textContent);
let paletteIdx = 0;
let paletteVisible = [];

function openPalette() {{
  const bd = document.getElementById('paletteBackdrop');
  bd.classList.add('open');
  const inp = document.getElementById('paletteInput');
  inp.value = '';
  renderPalette('');
  inp.focus();
}}

function closePalette() {{
  document.getElementById('paletteBackdrop').classList.remove('open');
}}

function renderPalette(q) {{
  const term = (q || '').trim().toLowerCase();
  const filtered = PALETTE_ITEMS.filter(item =>
    !term ||
    item.label.toLowerCase().includes(term) ||
    item.hint.toLowerCase().includes(term) ||
    item.group.toLowerCase().includes(term)
  ).slice(0, 32);
  paletteVisible = filtered;
  paletteIdx = 0;

  const container = document.getElementById('paletteResults');
  const frag = document.createDocumentFragment();
  if (!filtered.length) {{
    const empty = document.createElement('div');
    empty.className = 'palette-group';
    empty.textContent = 'No matches found';
    frag.appendChild(empty);
    container.replaceChildren(frag);
    return;
  }}
  let lastGroup = '';
  filtered.forEach((item, i) => {{
    if (item.group !== lastGroup) {{
      const grp = document.createElement('div');
      grp.className = 'palette-group';
      grp.textContent = item.group;
      frag.appendChild(grp);
      lastGroup = item.group;
    }}
    const a = document.createElement('a');
    a.className = 'palette-item' + (i === 0 ? ' selected' : '');
    const href = typeof item.href === 'string' && item.href.startsWith('#') ? item.href : '#';
    a.setAttribute('href', href);
    a.dataset.idx = String(i);
    const labelSpan = document.createElement('span');
    labelSpan.textContent = item.label;
    const hintSpan = document.createElement('span');
    hintSpan.className = 'palette-hint';
    hintSpan.textContent = item.hint;
    a.append(labelSpan, hintSpan);
    frag.appendChild(a);
  }});
  container.replaceChildren(frag);
}}

function handlePalettePick(idx) {{
  const item = paletteVisible[idx];
  closePalette();
  if (!item) return;
  if (typeof item.href === 'string' && item.href.startsWith('#tool-')) {{
    const el = document.querySelector(item.href);
    if (el) el.open = true;
  }}
  if (item.filter) {{
    activeTestament = 'ALL';
    document.querySelectorAll('.filter-btn').forEach(b => b.classList.toggle('active', b.dataset.filter === 'ALL'));
    const bs = document.getElementById('bookSearch');
    bs.value = item.filter;
    applyBookFilters();
  }}
}}

document.getElementById('paletteInput').addEventListener('keydown', e => {{
  if (!paletteVisible.length) return;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {{
    e.preventDefault();
    paletteIdx = (paletteIdx + (e.key === 'ArrowDown' ? 1 : -1) + paletteVisible.length) % paletteVisible.length;
    document.querySelectorAll('.palette-item').forEach((el, i) => {{
      el.classList.toggle('selected', i === paletteIdx);
      if (i === paletteIdx) el.scrollIntoView({{ block: 'nearest' }});
    }});
  }} else if (e.key === 'Enter') {{
    e.preventDefault();
    const sel = paletteVisible[paletteIdx];
    if (sel && typeof sel.href === 'string' && sel.href.startsWith('#')) {{
      window.location.hash = sel.href;
      handlePalettePick(paletteIdx);
    }}
  }}
}});
"""
    script_sha256 = base64.b64encode(hashlib.sha256(script_body.encode("utf-8")).digest()).decode("ascii")
    csp_policy = (
        "default-src 'none'; "
        "style-src 'unsafe-inline'; "
        f"script-src 'sha256-{script_sha256}'; "
        "img-src 'self' data:; "
        "base-uri 'none'; "
        "form-action 'none';"
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp_policy}">
<meta name="description" content="Complete offline Developer Guide and User Manual for the Tamil Bible MCP Server (திருவிவிலியம்).">
<title>Tamil Bible MCP — Developer Guide &amp; User Manual (v{esc(__version__)})</title>
<style>
/* ===== Design Tokens: Warm Editorial Parchment + Deep Indigo + Burnished Amber ===== */
:root {{
  --bg: #faf9f6;
  --surface: #ffffff;
  --surface-2: #f3f1ec;
  --surface-3: #eae7df;
  --text: #18181b;
  --text-soft: #3f3f46;
  --muted: #57534e;
  --border: #e5e1d8;
  --border-strong: #d4cfc3;

  --accent: #3730a3;
  --accent-hover: #312e81;
  --accent-soft: #eef2ff;
  --accent-ring: rgba(55, 48, 163, 0.25);
  --gold: #b45309;
  --gold-soft: #fef3c7;
  --emerald: #15803d;
  --emerald-soft: #dcfce7;
  --sky: #0369a1;
  --sky-soft: #e0f2fe;
  --rose: #b91c1c;
  --rose-soft: #fee2e2;

  --code-bg: #111622;
  --code-bar: #192033;
  --code-fg: #e6edf3;
  --code-muted: #94a3b8;

  --shadow-xs: 0 1px 2px rgba(24, 24, 27, 0.04);
  --shadow-sm: 0 2px 6px rgba(24, 24, 27, 0.05), 0 1px 2px rgba(24, 24, 27, 0.04);
  --shadow-lg: 0 20px 50px rgba(15, 23, 42, 0.16);

  --topbar-h: 58px;
  --sidebar-w: 268px;
  --rail-w: 210px;
  --radius: 14px;
  --radius-sm: 9px;

  --font-sans: "Noto Sans Tamil", "Tamil Sangam MN", "Latha", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  --font-serif: "Noto Serif Tamil", "Tamil Sangam MN", Georgia, "Times New Roman", serif;
  --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
}}

[data-theme="dark"] {{
  --bg: #0c0f17;
  --surface: #131826;
  --surface-2: #1b2235;
  --surface-3: #242d45;
  --text: #f1f0eb;
  --text-soft: #d6d5ce;
  --muted: #9aa3b5;
  --border: #252f47;
  --border-strong: #34415f;

  --accent: #a5b4fc;
  --accent-hover: #c7d2fe;
  --accent-soft: #1f2448;
  --accent-ring: rgba(165, 180, 252, 0.30);
  --gold: #fbbf24;
  --gold-soft: #3a2909;
  --emerald: #4ade80;
  --emerald-soft: #0b2e1d;
  --sky: #38bdf8;
  --sky-soft: #0d2a42;
  --rose: #fca5a5;
  --rose-soft: #3f161b;

  --code-bg: #070a11;
  --code-bar: #101624;
  --code-fg: #e2e8f0;
  --code-muted: #7e8da6;

  --shadow-xs: 0 1px 2px rgba(0, 0, 0, 0.35);
  --shadow-sm: 0 4px 12px rgba(0, 0, 0, 0.32);
  --shadow-lg: 0 24px 60px rgba(0, 0, 0, 0.65);
}}

*, *::before, *::after {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; font-size: 15px; }}
body {{
  margin: 0;
  font-family: var(--font-sans);
  background: var(--bg);
  color: var(--text);
  line-height: 1.65;
  -webkit-font-smoothing: antialiased;
}}
@media (prefers-reduced-motion: reduce) {{
  html {{ scroll-behavior: auto; }}
  *, *::before, *::after {{ transition: none !important; animation: none !important; }}
}}

/* Accessibility */
.skip-link {{
  position: absolute; left: -9999px; top: 0; z-index: 100;
  background: var(--accent); color: #fff; padding: 10px 16px; border-radius: 0 0 8px 0;
  font-weight: 700;
}}
.skip-link:focus {{ left: 0; }}
:focus-visible {{ outline: 2.5px solid var(--accent); outline-offset: 2px; border-radius: 6px; }}

a {{ color: var(--accent); text-decoration: none; }}
a:hover {{ text-decoration: underline; text-underline-offset: 3px; }}
code {{
  font-family: var(--font-mono); font-size: 0.86em;
  background: var(--surface-2); color: var(--text);
  padding: 0.14em 0.42em; border-radius: 6px; border: 1px solid var(--border);
}}
pre code {{ background: none; border: none; padding: 0; color: inherit; font-size: 0.84em; line-height: 1.55; }}
.mono {{ font-family: var(--font-mono); font-size: 0.88em; }}
.ta {{ font-family: var(--font-sans); }}
.muted {{ color: var(--muted); }}
.lead {{ color: var(--text-soft); font-size: 1.02rem; max-width: 72ch; margin: 0 0 14px; }}

/* Reading progress bar */
.progress-track {{
  position: fixed; top: 0; left: 0; right: 0; height: 2.5px; z-index: 80; background: transparent;
}}
.progress-bar {{
  height: 100%; width: 0%;
  background: linear-gradient(90deg, var(--accent), var(--gold));
  transition: width 0.08s linear;
}}

/* Topbar */
.topbar {{
  position: sticky; top: 0; z-index: 50; height: var(--topbar-h);
  display: flex; align-items: center; gap: 12px; padding: 0 20px;
  background: color-mix(in srgb, var(--surface) 88%, transparent);
  backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--border);
}}
.brand {{ display: flex; align-items: center; gap: 10px; font-weight: 800; font-size: 15px; letter-spacing: -0.015em; white-space: nowrap; color: var(--text); }}
.brand:hover {{ text-decoration: none; }}
.brand-mark {{
  width: 32px; height: 32px; border-radius: 9px; flex-shrink: 0;
  background: linear-gradient(135deg, #3730a3 0%, #6d28d9 60%, #b45309 100%);
  color: #fff; display: grid; place-items: center; font-size: 16px; font-weight: 800;
  box-shadow: 0 2px 8px rgba(55, 48, 163, 0.30);
}}
.version-tag {{
  font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 999px;
  background: var(--surface-2); color: var(--muted); border: 1px solid var(--border);
}}
.top-search-btn {{
  display: flex; align-items: center; gap: 10px;
  margin-left: 16px; min-width: 220px; max-width: 340px; flex: 1;
  padding: 6px 10px 6px 12px; border-radius: 10px;
  border: 1px solid var(--border); background: var(--surface-2); color: var(--muted);
  font-family: inherit; font-size: 13px; cursor: pointer; text-align: left;
  transition: border-color .15s, background .15s;
}}
.top-search-btn:hover {{ border-color: var(--border-strong); color: var(--text); }}
.kbd {{
  margin-left: auto; font-family: var(--font-mono); font-size: 11px; font-weight: 600;
  padding: 1px 6px; border-radius: 5px; background: var(--surface); border: 1px solid var(--border);
}}
.top-actions {{ margin-left: auto; display: flex; align-items: center; gap: 6px; }}
.icon-btn {{
  font-family: inherit; font-size: 12.5px; font-weight: 600;
  border: 1px solid var(--border); background: var(--surface); color: var(--text-soft);
  border-radius: 8px; padding: 6px 11px; cursor: pointer; white-space: nowrap;
  transition: background .15s, border-color .15s;
}}
.icon-btn:hover {{ background: var(--surface-2); border-color: var(--border-strong); color: var(--text); }}
.menu-btn {{ display: none; }}

/* 3-column shell */
.shell {{ display: flex; min-height: calc(100vh - var(--topbar-h)); }}
.sidebar {{
  width: var(--sidebar-w); flex-shrink: 0;
  position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h));
  overflow-y: auto; padding: 20px 14px 36px;
  background: var(--bg); border-right: 1px solid var(--border);
}}
.nav-section-title {{
  display: flex; align-items: center; justify-content: space-between;
  font-size: 10.5px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.08em;
  color: var(--muted); padding: 0 10px; margin: 18px 0 6px;
}}
.nav-section-title:first-child {{ margin-top: 2px; }}
.nav-link {{
  display: flex; align-items: center; justify-content: space-between;
  padding: 6px 10px; border-radius: 8px; font-size: 13.5px; font-weight: 500;
  color: var(--text-soft); margin-bottom: 1px; transition: background .12s, color .12s;
}}
.nav-link:hover {{ background: var(--surface-2); color: var(--text); text-decoration: none; }}
.nav-link.active {{
  background: var(--accent-soft); color: var(--accent); font-weight: 650;
}}
.nav-count {{ font-size: 11px; color: var(--muted); font-family: var(--font-mono); }}
.nav-link.active .nav-count {{ color: var(--accent); }}

.content-col {{
  flex: 1; min-width: 0; padding: 30px 44px 96px;
  max-width: 960px; margin: 0 auto;
}}

.rail {{
  width: var(--rail-w); flex-shrink: 0;
  position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h));
  overflow-y: auto; padding: 26px 18px 32px 0;
}}
.rail-title {{
  font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.08em;
  color: var(--muted); margin: 0 0 10px 12px;
}}
.rail-list {{ border-left: 1px solid var(--border); padding-left: 0; margin: 0; list-style: none; }}
.rail-link {{
  display: block; padding: 4px 0 4px 12px; font-size: 12.5px; color: var(--muted);
  border-left: 2px solid transparent; margin-left: -1px; transition: color .12s, border-color .12s;
}}
.rail-link:hover {{ color: var(--text); text-decoration: none; }}
.rail-link.active {{ color: var(--accent); border-left-color: var(--accent); font-weight: 600; }}
.rail-card {{
  margin: 22px 0 0 12px; padding: 12px; border-radius: 10px;
  background: var(--surface); border: 1px solid var(--border); font-size: 12px; color: var(--muted);
}}
.rail-card strong {{ display: block; color: var(--text); margin-bottom: 4px; font-size: 12.5px; }}

/* Sections & Headings */
section {{ margin-bottom: 54px; scroll-margin-top: calc(var(--topbar-h) + 20px); }}
.part-eyebrow {{
  display: inline-flex; align-items: center; gap: 7px;
  font-size: 11px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.09em;
  color: var(--gold); background: var(--gold-soft);
  padding: 4px 11px; border-radius: 999px; margin-bottom: 10px;
}}
.part-eyebrow.indigo {{ color: var(--accent); background: var(--accent-soft); }}
h1 {{
  font-size: clamp(1.9rem, 3.2vw, 2.65rem); line-height: 1.13; letter-spacing: -0.028em;
  margin: 6px 0 12px; font-weight: 800;
}}
h2 {{
  display: flex; align-items: center; gap: 8px;
  font-size: 1.5rem; font-weight: 750; letter-spacing: -0.02em;
  margin: 0 0 14px; padding-bottom: 10px; border-bottom: 1px solid var(--border);
}}
h2 .anchor-btn {{
  opacity: 0; font-size: 0.85em; color: var(--muted); background: none; border: none;
  cursor: pointer; padding: 0 4px; transition: opacity .15s;
}}
h2:hover .anchor-btn, h2 .anchor-btn:focus {{ opacity: 1; }}
h3 {{ font-size: 1.06rem; font-weight: 700; margin: 22px 0 8px; letter-spacing: -0.01em; }}
.subhead {{ font-size: 11.5px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.07em; color: var(--muted); margin: 14px 0 6px; }}

/* Hero */
.hero {{
  position: relative; overflow: hidden;
  border-radius: 18px; padding: 34px 34px 28px;
  background:
    radial-gradient(620px circle at 92% -10%, rgba(180, 83, 9, 0.13), transparent 55%),
    radial-gradient(560px circle at 0% 105%, rgba(55, 48, 163, 0.12), transparent 58%),
    var(--surface);
  border: 1px solid var(--border);
  box-shadow: var(--shadow-sm);
  margin-bottom: 24px;
}}
.hero-ta {{
  font-family: var(--font-serif); font-size: 1.12rem; color: var(--gold); font-weight: 600;
  margin: 0 0 10px;
}}
.hero-lead {{ color: var(--text-soft); font-size: 1.03rem; max-width: 64ch; margin: 0 0 22px; }}
.hero-cta {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 24px; }}
.btn-primary, .btn-secondary {{
  display: inline-flex; align-items: center; gap: 6px;
  padding: 9px 16px; border-radius: 10px; font-size: 13.5px; font-weight: 650;
  transition: transform .1s, background .15s, border-color .15s;
}}
.btn-primary {{ background: var(--accent); color: #fff; border: 1px solid var(--accent); }}
.btn-primary:hover {{ background: var(--accent-hover); text-decoration: none; }}
.btn-secondary {{ background: var(--surface); color: var(--text); border: 1px solid var(--border-strong); }}
.btn-secondary:hover {{ background: var(--surface-2); text-decoration: none; }}

.kpi-grid {{
  display: grid; grid-template-columns: repeat(auto-fit, minmax(122px, 1fr));
  gap: 10px; padding-top: 18px; border-top: 1px solid var(--border);
}}
.kpi {{ padding: 4px 2px; }}
.kpi .val {{ font-size: 1.38rem; font-weight: 800; letter-spacing: -0.02em; line-height: 1.15; font-variant-numeric: tabular-nums; }}
.kpi .lbl {{ font-size: 11.5px; color: var(--muted); margin-top: 2px; }}

/* Cards & Callouts */
.card {{
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 20px 22px; box-shadow: var(--shadow-xs); margin-bottom: 16px;
}}
.grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; }}
.grid-3 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; }}
.callout {{
  display: flex; gap: 12px; align-items: flex-start;
  padding: 14px 18px; border-radius: 12px; margin: 16px 0; font-size: 14px;
  background: var(--surface); border: 1px solid var(--border); border-left: 4px solid var(--accent);
}}
.callout.ok {{ border-left-color: var(--emerald); background: color-mix(in srgb, var(--emerald-soft) 35%, var(--surface)); }}
.callout.warn {{ border-left-color: var(--gold); background: color-mix(in srgb, var(--gold-soft) 38%, var(--surface)); }}
.callout-icon {{ font-size: 1.1rem; line-height: 1.4; flex-shrink: 0; }}

/* Scripture showcase card */
.scripture-card {{
  position: relative; padding: 22px 26px; border-radius: 14px;
  background: var(--surface); border: 1px solid var(--border);
  box-shadow: var(--shadow-xs); margin: 14px 0;
  border-left: 4px solid var(--gold);
}}
.scripture-meta {{ display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; align-items: center; margin-bottom: 8px; }}
.scripture-ref {{ font-weight: 700; color: var(--gold); font-size: 13.5px; }}
.scripture-heading {{ font-size: 12.5px; color: var(--muted); font-style: italic; }}
.scripture-text {{ font-family: var(--font-serif); font-size: 1.16rem; line-height: 1.78; margin: 0; color: var(--text); }}
.poetry-line {{ padding-left: 14px; border-left: 2px solid var(--border-strong); margin: 4px 0; font-family: var(--font-serif); font-size: 1.03rem; }}

/* Distribution bars */
.dist-list {{ display: flex; flex-direction: column; gap: 12px; margin: 14px 0 20px; }}
.dist-meta {{ display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; font-size: 13.5px; margin-bottom: 5px; }}
.dist-track {{ height: 9px; border-radius: 999px; background: var(--surface-2); overflow: hidden; border: 1px solid var(--border); }}
.dist-fill {{ height: 100%; border-radius: 999px; }}
.fill-ot {{ background: linear-gradient(90deg, #0284c7, #38bdf8); }}
.fill-dc {{ background: linear-gradient(90deg, #b45309, #f59e0b); }}
.fill-nt {{ background: linear-gradient(90deg, #15803d, #22c55e); }}

/* Pills */
.pill-row {{ display: flex; gap: 6px; flex-wrap: wrap; }}
.pill {{
  display: inline-flex; align-items: center; font-size: 10.5px; font-weight: 700;
  padding: 2px 8px; border-radius: 999px; letter-spacing: 0.02em; white-space: nowrap;
}}
.pill-ok, .pill-t-nt {{ background: var(--emerald-soft); color: var(--emerald); }}
.pill-info, .pill-t-ot {{ background: var(--sky-soft); color: var(--sky); }}
.pill-t-dc, .pill-req {{ background: var(--gold-soft); color: var(--gold); }}
.pill-opt, .pill-neutral {{ background: var(--surface-2); color: var(--muted); border: 1px solid var(--border); }}
.weight-pill {{
  font-family: var(--font-mono); font-size: 12px; font-weight: 700;
  background: var(--accent-soft); color: var(--accent); padding: 2px 8px; border-radius: 999px;
}}
.code-chip {{ background: var(--accent-soft); color: var(--accent); border-color: transparent; font-weight: 600; }}
.env-key {{ background: var(--surface-2); color: var(--text); font-weight: 600; }}
.type-code {{ color: var(--accent); background: transparent; border: none; padding: 0; font-size: 0.85em; }}
.muted-code {{ color: var(--muted); background: transparent; border: none; padding: 0; font-size: 0.85em; }}

/* Tabs */
.tabs {{ margin: 14px 0 20px; }}
.tablist {{
  display: inline-flex; flex-wrap: wrap; gap: 4px;
  padding: 4px; border-radius: 11px; background: var(--surface-2); border: 1px solid var(--border);
  margin-bottom: 10px;
}}
.tab-btn {{
  font-family: inherit; font-size: 13px; font-weight: 600;
  padding: 6px 13px; border-radius: 8px; border: none; background: transparent;
  color: var(--muted); cursor: pointer; transition: background .15s, color .15s;
}}
.tab-btn:hover {{ color: var(--text); }}
.tab-btn.active {{ background: var(--surface); color: var(--text); box-shadow: var(--shadow-xs); }}
.tab-panel {{ display: none; }}
.tab-panel.active {{ display: block; }}

/* Code blocks */
.code-wrap {{
  margin: 10px 0 14px; border-radius: 12px; overflow: hidden;
  border: 1px solid var(--border-strong); background: var(--code-bg);
  box-shadow: var(--shadow-xs);
}}
.code-head {{
  display: flex; justify-content: space-between; align-items: center;
  padding: 7px 14px; background: var(--code-bar); border-bottom: 1px solid rgba(255,255,255,0.06);
}}
.code-lang {{ font-family: var(--font-mono); font-size: 11.5px; color: var(--code-muted); text-transform: lowercase; }}
.copy-btn {{
  font-family: inherit; font-size: 11.5px; font-weight: 600;
  color: #cbd5e1; background: rgba(255,255,255,0.08);
  border: 1px solid rgba(255,255,255,0.12); border-radius: 6px;
  padding: 3px 9px; cursor: pointer; transition: background .15s;
}}
.copy-btn:hover {{ background: rgba(255,255,255,0.16); color: #fff; }}
.copy-btn.copied {{ background: #15803d; border-color: #16a34a; color: #fff; }}
pre {{ margin: 0; padding: 15px 16px; overflow-x: auto; color: var(--code-fg); }}

/* Tool accordions */
.toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 12px 0 14px; }}
.search-input {{
  flex: 1; min-width: 210px; padding: 8px 12px; border-radius: 9px;
  border: 1px solid var(--border); background: var(--surface); color: var(--text);
  font-family: inherit; font-size: 13.5px;
}}
.search-input:focus {{ border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-ring); outline: none; }}
.tool-accordion {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
  margin-bottom: 10px; overflow: hidden; box-shadow: var(--shadow-xs);
  transition: border-color .15s;
}}
.tool-accordion[open] {{ border-color: var(--border-strong); }}
.tool-summary {{
  list-style: none; cursor: pointer;
  display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
  padding: 14px 18px; user-select: none;
  transition: background .12s;
}}
.tool-summary::-webkit-details-marker {{ display: none; }}
.tool-summary:hover {{ background: var(--surface-2); }}
.tool-summary-main {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-width: 0; }}
.tool-chevron {{
  display: inline-block; width: 14px; font-size: 16px; font-weight: 700; color: var(--muted);
  transition: transform .18s ease;
}}
.tool-accordion[open] .tool-chevron {{ transform: rotate(90deg); color: var(--accent); }}
.tool-name {{ font-size: 0.96em; font-weight: 700; background: var(--accent-soft); color: var(--accent); border: none; padding: 3px 9px; }}
.tool-subtitle {{ font-size: 13.5px; color: var(--muted); }}
.tool-body {{ padding: 4px 18px 18px; border-top: 1px solid var(--border); }}
.tool-desc {{ margin: 12px 0 8px; color: var(--text-soft); font-size: 14px; }}
.inner-schema {{ margin-top: 10px; }}
.inner-schema summary {{ cursor: pointer; font-size: 12.5px; font-weight: 600; color: var(--accent); padding: 4px 0; }}

/* Tables */
.table-wrap {{
  overflow-x: auto; margin: 10px 0 16px;
  background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
  box-shadow: var(--shadow-xs);
}}
table {{ width: 100%; border-collapse: collapse; font-size: 13.5px; }}
th, td {{ text-align: left; padding: 10px 13px; border-bottom: 1px solid var(--border); vertical-align: top; }}
th {{
  background: var(--surface-2); font-size: 11px; font-weight: 800;
  text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); white-space: nowrap;
}}
tbody tr:last-child td {{ border-bottom: none; }}
tbody tr:hover {{ background: color-mix(in srgb, var(--surface-2) 55%, transparent); }}
td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
.book-ta {{ font-weight: 600; }}
.param-name {{ white-space: nowrap; }}
.bounds-cell {{ font-size: 12px; color: var(--muted); white-space: nowrap; }}

/* Filter chips */
.filter-btn {{
  font-family: inherit; font-size: 12.5px; font-weight: 650;
  padding: 6px 13px; border-radius: 999px; cursor: pointer;
  border: 1px solid var(--border); background: var(--surface); color: var(--text-soft);
  transition: background .15s, color .15s, border-color .15s;
}}
.filter-btn:hover {{ border-color: var(--border-strong); color: var(--text); }}
.filter-btn.active {{ background: var(--accent); border-color: var(--accent); color: #fff; }}

/* Architecture SVG */
.arch-card {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 16px;
  padding: 20px; box-shadow: var(--shadow-xs); overflow-x: auto; margin-bottom: 16px;
}}
.arch-svg {{ width: 100%; min-width: 720px; height: auto; display: block; }}
.svg-tier {{ fill: var(--muted); font-size: 9.5px; font-weight: 800; letter-spacing: 0.1em; font-family: var(--font-sans); }}
.svg-node {{ stroke-width: 1.5; }}
.svg-client {{ fill: var(--surface-2); stroke: var(--border-strong); }}
.svg-edge {{ fill: var(--sky-soft); stroke: var(--sky); }}
.svg-sec {{ fill: var(--gold-soft); stroke: var(--gold); }}
.svg-mcp {{ fill: var(--accent-soft); stroke: var(--accent); stroke-width: 1.8; }}
.svg-core {{ fill: var(--surface-2); stroke: var(--accent); }}
.svg-db {{ fill: var(--emerald-soft); stroke: var(--emerald); }}
.svg-src {{ fill: var(--surface); stroke: var(--border-strong); stroke-dasharray: 5 3; }}
.svg-title {{ fill: var(--text); font-size: 12.5px; font-weight: 700; font-family: var(--font-sans); }}
.svg-sub {{ fill: var(--muted); font-size: 10.5px; font-family: var(--font-sans); }}
.svg-micro {{ fill: var(--muted); font-size: 9px; font-weight: 700; font-family: var(--font-mono); }}
.svg-div {{ stroke: var(--border-strong); stroke-width: 1; }}
.svg-line {{ stroke: var(--muted); stroke-width: 1.6; fill: none; }}
.svg-dash {{ stroke-dasharray: 4 3; }}
.svg-arrow {{ fill: var(--muted); }}

/* Security cards */
.sec-card h4 {{ margin: 0 0 6px; font-size: 14px; font-weight: 700; display: flex; align-items: center; gap: 6px; }}
.sec-card p {{ margin: 0; font-size: 13.5px; color: var(--muted); }}

/* Command palette modal (Cmd+K) */
.modal-backdrop {{
  position: fixed; inset: 0; z-index: 90; display: none;
  background: rgba(12, 15, 23, 0.56); backdrop-filter: blur(4px);
  padding: 12vh 16px 16px;
}}
.modal-backdrop.open {{ display: block; }}
.modal {{
  max-width: 600px; margin: 0 auto; border-radius: 16px; overflow: hidden;
  background: var(--surface); border: 1px solid var(--border-strong);
  box-shadow: var(--shadow-lg);
}}
.modal-input-wrap {{
  display: flex; align-items: center; gap: 10px;
  padding: 12px 16px; border-bottom: 1px solid var(--border);
}}
.modal-input {{
  flex: 1; border: none; background: transparent; color: var(--text);
  font-family: inherit; font-size: 15px; outline: none;
}}
.modal-results {{ max-height: 55vh; overflow-y: auto; padding: 8px; }}
.palette-group {{ font-size: 10.5px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); padding: 8px 10px 4px; }}
.palette-item {{
  display: flex; justify-content: space-between; align-items: center; gap: 12px;
  padding: 9px 12px; border-radius: 9px; cursor: pointer; color: var(--text);
  text-decoration: none; font-size: 13.5px;
}}
.palette-item:hover, .palette-item.selected {{ background: var(--accent-soft); color: var(--accent); text-decoration: none; }}
.palette-hint {{ font-size: 12px; color: var(--muted); white-space: nowrap; }}
.modal-foot {{
  display: flex; justify-content: space-between; padding: 8px 16px;
  font-size: 11.5px; color: var(--muted); background: var(--surface-2); border-top: 1px solid var(--border);
}}

/* Toast */
.toast {{
  position: fixed; bottom: 20px; right: 20px; z-index: 95;
  padding: 9px 14px; border-radius: 10px; font-size: 13px; font-weight: 600;
  background: var(--text); color: var(--bg); box-shadow: var(--shadow-lg);
  opacity: 0; transform: translateY(10px); pointer-events: none;
  transition: opacity .2s, transform .2s;
}}
.toast.show {{ opacity: 1; transform: translateY(0); }}

/* FAQ */
.faq-item {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
  margin-bottom: 10px; overflow: hidden;
}}
.faq-item summary {{
  padding: 13px 18px; cursor: pointer; font-weight: 650; font-size: 14px;
  list-style: none; display: flex; justify-content: space-between; align-items: center;
}}
.faq-item summary::-webkit-details-marker {{ display: none; }}
.faq-item summary::after {{ content: "+"; color: var(--muted); font-size: 18px; font-weight: 500; }}
.faq-item[open] summary::after {{ content: "−"; color: var(--accent); }}
.faq-item .faq-body {{ padding: 0 18px 16px; color: var(--text-soft); font-size: 13.5px; }}

/* Footer */
footer {{
  margin-top: 56px; padding-top: 20px; border-top: 1px solid var(--border);
  font-size: 13px; color: var(--muted);
  display: flex; justify-content: space-between; flex-wrap: wrap; gap: 10px;
}}

/* Responsive breakpoints */
@media (max-width: 1220px) {{
  .rail {{ display: none; }}
  .content-col {{ padding: 26px 28px 80px; }}
}}
@media (max-width: 880px) {{
  .menu-btn {{ display: inline-flex; }}
  .top-search-btn {{ min-width: 0; max-width: none; margin-left: 4px; }}
  .top-search-btn .label-text, .version-tag {{ display: none; }}
  .sidebar {{
    position: fixed; left: 0; top: var(--topbar-h); z-index: 45;
    background: var(--surface); transform: translateX(-100%);
    transition: transform .2s ease; box-shadow: var(--shadow-lg);
  }}
  .sidebar.open {{ transform: translateX(0); }}
  .content-col {{ padding: 20px 16px 64px; }}
  .hero {{ padding: 24px 20px; }}
}}
@media print {{
  :root, [data-theme="dark"] {{
    --bg: #fff; --surface: #fff; --surface-2: #f4f4f5; --text: #111; --text-soft: #222;
    --muted: #555; --border: #ddd; --code-bg: #f6f6f7; --code-bar: #eee; --code-fg: #111;
  }}
  .topbar, .sidebar, .rail, .progress-track, .copy-btn, .toolbar, .tablist, .modal-backdrop, .toast, .anchor-btn {{ display: none !important; }}
  .content-col {{ max-width: 100%; padding: 0; }}
  .tab-panel {{ display: block !important; margin-bottom: 12px; }}
  .tool-accordion, .faq-item {{ break-inside: avoid; }}
  .hero, .card, .arch-card {{ box-shadow: none; }}
}}
</style>
</head>
<body>
<a class="skip-link" href="#main-content">Skip to content</a>
<div class="progress-track" aria-hidden="true"><div class="progress-bar" id="progressBar"></div></div>

<header class="topbar">
  <button class="icon-btn menu-btn" type="button" data-action="toggle-sidebar" aria-label="Toggle navigation menu">☰</button>
  <a class="brand" href="#overview">
    <span class="brand-mark" aria-hidden="true">த</span>
    <span>Tamil Bible MCP</span>
  </a>
  <span class="version-tag">v{esc(__version__)}</span>

  <button class="top-search-btn" type="button" data-action="open-palette" aria-label="Quick search">
    <span>🔍</span>
    <span class="label-text">Search docs, tools, 75 books…</span>
    <span class="kbd">⌘K</span>
  </button>

  <div class="top-actions">
    <button class="icon-btn" type="button" data-action="print">Print / PDF</button>
    <button class="icon-btn" type="button" id="themeBtn" data-action="toggle-theme" aria-label="Toggle color theme">🌙 Dark</button>
  </div>
</header>

<div class="shell">
  <aside class="sidebar" id="sidebar" aria-label="Documentation navigation">
    <div class="nav-section-title">Overview</div>
    <a class="nav-link" href="#overview">Introduction</a>
    <a class="nav-link" href="#testaments">Canon &amp; Corpus</a>

    <div class="nav-section-title">Part I · User Manual</div>
    <a class="nav-link" href="#user-quickstart">Connect AI Clients</a>
    <a class="nav-link" href="#citations">Citation Syntax</a>
    <a class="nav-link" href="#tamil-search-guide">Tamil Search Modes</a>
    <a class="nav-link" href="#tools-reference">MCP Tools <span class="nav-count">{len(tools)}</span></a>
    <a class="nav-link" href="#resources-prompts">Resources &amp; Prompts <span class="nav-count">{len(resources) + len(resource_templates) + len(prompts)}</span></a>
    <a class="nav-link" href="#books-catalog">75-Book Reference <span class="nav-count">{len(books_resp.books)}</span></a>

    <div class="nav-section-title">Part II · Developer Guide</div>
    <a class="nav-link" href="#dev-architecture">Architecture &amp; Modules</a>
    <a class="nav-link" href="#dev-schema">SQLite &amp; FTS5 Schema</a>
    <a class="nav-link" href="#dev-etl">ETL &amp; Editorial Markers</a>
    <a class="nav-link" href="#dev-config">Environment Variables</a>
    <a class="nav-link" href="#dev-security">HTTP Security &amp; Docker</a>
    <a class="nav-link" href="#dev-testing">Tests &amp; Project Skills</a>
    <a class="nav-link" href="#faq">Troubleshooting FAQ</a>
  </aside>

  <main class="content-col" id="main-content">
    <!-- HERO / OVERVIEW -->
    <section id="overview">
      <div class="hero">
        <p class="hero-ta">திருவிவிலியம் · பொது மொழிபெயர்ப்பு</p>
        <h1>Tamil Bible MCP Server</h1>
        <p class="hero-lead">
          Complete <strong>User Manual &amp; Developer Guide</strong> for the production-ready,
          strictly read-only Model Context Protocol server exposing the 75-book Tamil Catholic Bible
          with NFC-normalized Tamil text, morphological + trigram FTS5 search, and hardened
          <code>stdio</code> &amp; <code>streamable-http</code> transports.
        </p>
        <div class="hero-cta">
          <a class="btn-primary" href="#user-quickstart">Get Started →</a>
          <a class="btn-secondary" href="#tools-reference">Explore {len(tools)} Tools</a>
          <a class="btn-secondary" href="#dev-architecture">Developer Guide</a>
        </div>
        <div class="kpi-grid">
          <div class="kpi"><div class="val">{stats.book_count}</div><div class="lbl">Canonical Books</div></div>
          <div class="kpi"><div class="val">{stats.verse_rows:,}</div><div class="lbl">Verses (<code>V</code>)</div></div>
          <div class="kpi"><div class="val">{stats.heading_rows:,}</div><div class="lbl">Headings (<code>T</code>)</div></div>
          <div class="kpi"><div class="val">{(stats.unique_tamil_tokens or 0):,}</div><div class="lbl">Tamil Tokens</div></div>
          <div class="kpi"><div class="val">{_format_mib(stats.db_size_bytes)}</div><div class="lbl">SQLite + FTS5</div></div>
          <div class="kpi"><div class="val">{len(tools)} / {len(resources) + len(resource_templates)} / {len(prompts)}</div><div class="lbl">Tools / Res / Prompts</div></div>
        </div>
      </div>

      <div class="callout ok">
        <span class="callout-icon" aria-hidden="true">🛡️</span>
        <div>
          <strong>Read-Only by Construction:</strong> The source dump (<code>t_mybibleview.sql</code>) is opened strictly in binary read mode (<code>rb</code>) during offline ETL and never modified. Runtime queries run over SQLite URI <code>?mode=ro</code> with <code>PRAGMA query_only = ON</code>.
        </div>
      </div>
    </section>

    <!-- CANON -->
    <section id="testaments">
      <h2>Canon &amp; Corpus Breakdown <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="testaments" aria-label="Copy link">#</button></h2>
      <p class="lead">
        Migrated from <code>{esc(stats.source_engine)}</code> (declared <code>{esc(stats.source_charset_declared)}</code>) into
        <code>{esc(stats.runtime_engine)}</code> with <code>{esc(stats.unicode_normalization)}</code> normalization.
        <strong>{stats.placeholder_rows_resolved}</strong> merged <code>"Same as above"</code> rows resolve transparently to their parent verse.
      </p>

      <div class="card">
        <div class="dist-list">{testament_bars}</div>
      </div>

      <div class="table-wrap">
        <table>
          <thead><tr><th>Canon</th><th>English</th><th>Tamil</th><th class="num">Books</th><th class="num">Chapters*</th><th class="num">Verses</th><th class="num">Headings</th></tr></thead>
          <tbody>{testament_rows}</tbody>
        </table>
      </div>
      <p class="muted">* Sirach includes prologue chapter <code>0</code> (<code>44000000–44000035</code>). Baruch chapter <code>6</code> also contains an intro verse at <code>45006000</code> (<code>type='V'</code>).</p>
    </section>

    <!-- PART I: USER MANUAL -->
    <section id="user-quickstart">
      <span class="part-eyebrow">Part I · User Manual</span>
      <h2>Connect AI Clients <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="user-quickstart" aria-label="Copy link">#</button></h2>
      <p class="lead">Choose your client transport below. Both share identical tools, schemas, and Tamil search quality.</p>

      <div class="tabs" data-tabgroup="clients">
        <div class="tablist" role="tablist" aria-label="Client setup guides">
          <button class="tab-btn active" type="button" role="tab" aria-selected="true" data-tab-group="clients" data-tab-btn="claude">Claude Desktop (stdio)</button>
          <button class="tab-btn" type="button" role="tab" aria-selected="false" data-tab-group="clients" data-tab-btn="http">Streamable HTTP</button>
          <button class="tab-btn" type="button" role="tab" aria-selected="false" data-tab-group="clients" data-tab-btn="inspector">MCP Inspector</button>
          <button class="tab-btn" type="button" role="tab" aria-selected="false" data-tab-group="clients" data-tab-btn="docker">Docker Compose</button>
        </div>

        <div class="tab-panel active" data-tab="claude">
          <p class="muted">Add to <code>~/Library/Application Support/Claude/claude_desktop_config.json</code> and restart Claude Desktop:</p>
          {_render_code_block(claude_cfg, "json", "claude_desktop_config.json")}
        </div>
        <div class="tab-panel" data-tab="http">
          <p class="muted">Exposes <code>/mcp</code>, <code>/healthz</code>, and <code>/readyz</code> for ChatGPT and remote MCP clients:</p>
          {_render_code_block(http_cmd, "bash", "Start HTTP server")}
        </div>
        <div class="tab-panel" data-tab="inspector">
          <p class="muted">Launch the interactive web UI to call tools, browse <code>bible://</code> resources, and test prompts:</p>
          {_render_code_block(inspector_cmd, "bash", "MCP Inspector")}
        </div>
        <div class="tab-panel" data-tab="docker">
          <p class="muted">Runs as a non-root container with read-only rootfs and <code>:ro</code> DB mount:</p>
          {_render_code_block(docker_cmd, "bash", "Docker Compose")}
        </div>
      </div>

      <h3>Live Response Preview — <code>get_verse("யோவா 3:16")</code></h3>
      <div class="tabs" data-tabgroup="sample">
        <div class="tablist" role="tablist" aria-label="Sample response views">
          <button class="tab-btn active" type="button" role="tab" aria-selected="true" data-tab-group="sample" data-tab-btn="rendered">Scripture Card</button>
          <button class="tab-btn" type="button" role="tab" aria-selected="false" data-tab-group="sample" data-tab-btn="text">content[0].text</button>
          <button class="tab-btn" type="button" role="tab" aria-selected="false" data-tab-group="sample" data-tab-btn="json">Compact JSON</button>
          <button class="tab-btn" type="button" role="tab" aria-selected="false" data-tab-group="sample" data-tab-btn="curl">curl Request</button>
        </div>

        <div class="tab-panel active" data-tab="rendered">
          <div class="scripture-card">
            <div class="scripture-meta">
              <span class="scripture-ref">{esc(sample_verse.verse.reference_ta)} · {esc(sample_verse.verse.reference_en)}</span>
              <span class="scripture-heading">{esc(sample_verse.section_heading or "")}</span>
            </div>
            <p class="scripture-text">{esc(sample_verse.verse.text)}</p>
          </div>
        </div>
        <div class="tab-panel" data-tab="text">
          <p class="muted">Concise human-readable text emitted in <code>content[0].text</code> — zero redundant JSON duplication.</p>
          {_render_code_block(sample_verse_text, "text", "content[0].text")}
        </div>
        <div class="tab-panel" data-tab="json">
          <p class="muted">Strict typed <code>structuredContent</code> with <code>null</code> keys and empty optional lists stripped.</p>
          {_render_code_block(sample_verse_payload, "json", "JSON-RPC 2.0 CallToolResult")}
        </div>
        <div class="tab-panel" data-tab="curl">
          {_render_code_block(curl_smoke, "bash", "curl")}
        </div>
      </div>
    </section>

    <!-- CITATIONS -->
    <section id="citations">
      <h2>Citation Syntax Guide <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="citations" aria-label="Copy link">#</button></h2>
      <p class="lead">Pass Tamil names, English names, standard abbreviations, 3-letter codes, or 8-digit canonical <code>BBCCCVVV</code> IDs.</p>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Style</th><th>Examples</th><th>Behavior</th></tr></thead>
          <tbody>
            <tr><td><strong>Tamil abbreviations</strong></td><td class="ta"><code>தொநூ 1:1</code> <code>மத் 5:3-12</code> <code>யோவா 3:16</code></td><td>Supports full names, abbreviations, and aliases.</td></tr>
            <tr><td><strong>English citations</strong></td><td><code>Gen 1:1</code> <code>1 Cor 13:4-8</code> <code>Psalm 23</code></td><td>Resolves single verses, ranges, or whole chapters.</td></tr>
            <tr><td><strong>Sirach prologue</strong></td><td class="ta"><code>சீரா 0:1</code> <code>Sir 0:1</code></td><td>Explicitly supports chapter <code>0</code> (<code>44000000–44000035</code>).</td></tr>
            <tr><td><strong>8-digit ID</strong></td><td><code>01001001</code> <code>52003016</code> <code>19035027</code></td><td>Canonical <code>BB</code> (book) + <code>CCC</code> (ch) + <code>VVV</code> (verse).</td></tr>
            <tr><td><strong>Merged verses</strong></td><td><code>02031005</code> (<code>Exod 31:5</code>)</td><td>Auto-resolves to parent <code>{esc(sample_placeholder.verse.merged_from or "02031004")}</code>.</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- SEARCH GUIDE -->
    <section id="tamil-search-guide">
      <h2>Tamil Search Modes &amp; RRF Fusion <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="tamil-search-guide" aria-label="Copy link">#</button></h2>
      <p class="lead">
        Because Tamil is agglutinative, 542,713 tokens expand into <strong>{(stats.unique_tamil_tokens or 0):,}</strong> unique forms
        (e.g. <code>கடவுள்</code>, <code>கடவுளின்</code>, <code>கடவுளுக்கு</code>, <code>கடவுளாகிய</code>).
        Default <code>mode="auto"</code> fuses <strong>5 strategies</strong> with Reciprocal Rank Fusion (<code>k = {_RRF_K:.0f}</code>).
      </p>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Strategy</th><th class="num">Weight</th><th>Description</th></tr></thead>
          <tbody>{strategy_rows}</tbody>
        </table>
      </div>
      <h3>Live Sample — <code>search_bible(query="கடவுள்", mode="auto", limit=4)</code></h3>
      {_render_code_block(sample_search_text, "text", "search_bible output")}
    </section>

    <!-- TOOLS -->
    <section id="tools-reference">
      <h2>MCP Tools Reference <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="tools-reference" aria-label="Copy link">#</button></h2>
      <p class="lead">
        Live-introspected directly from FastMCP. Every tool is annotated
        <code>readOnlyHint=True</code>, <code>idempotentHint=True</code>, and <code>openWorldHint=False</code>.
      </p>
      <div class="toolbar">
        <input class="search-input" id="toolSearch" type="search" placeholder="Filter tools by name, parameter, or description…">
        <button class="icon-btn" type="button" data-action="expand-tools">Expand all</button>
        <button class="icon-btn" type="button" data-action="collapse-tools">Collapse all</button>
      </div>
      {_render_tools_html(tools)}
    </section>

    <!-- RESOURCES & PROMPTS -->
    <section id="resources-prompts">
      <h2>Resources &amp; Prompts <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="resources-prompts" aria-label="Copy link">#</button></h2>
      <h3>Read-Only Resources ({len(resources) + len(resource_templates)})</h3>
      <div class="table-wrap">
        <table>
          <thead><tr><th>URI / Template</th><th>Title</th><th>MIME</th><th>Description</th></tr></thead>
          <tbody>{resource_rows}</tbody>
        </table>
      </div>
      <h3>Guided Study Prompts ({len(prompts)})</h3>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Name</th><th>Title</th><th>Arguments</th><th>Description</th></tr></thead>
          <tbody>{prompt_rows}</tbody>
        </table>
      </div>
    </section>

    <!-- 75 BOOKS -->
    <section id="books-catalog">
      <h2>Canonical 75-Book Reference <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="books-catalog" aria-label="Copy link">#</button></h2>
      <div class="toolbar">
        <button class="filter-btn active" type="button" data-filter="ALL">All (75)</button>
        <button class="filter-btn" type="button" data-filter="OT">OT (39)</button>
        <button class="filter-btn" type="button" data-filter="DC">DC (9)</button>
        <button class="filter-btn" type="button" data-filter="NT">NT (27)</button>
        <input class="search-input" id="bookSearch" type="search" placeholder="Search Tamil name, English name, abbr, code, alias…">
      </div>
      <div class="table-wrap">
        <table id="booksTable">
          <thead><tr><th>#</th><th>Code</th><th>Tamil Name</th><th>English Name</th><th>TA Abbr</th><th>EN Abbr</th><th>Canon</th><th class="num">Ch</th><th class="num">Verses</th><th class="num">Headings</th></tr></thead>
          <tbody>{_render_books_rows(books_resp.books)}</tbody>
        </table>
      </div>
      <p class="muted" id="bookCountNote">Showing {len(books_resp.books)} of {len(books_resp.books)} books.</p>
    </section>

    <!-- PART II: DEVELOPER GUIDE -->
    <section id="dev-architecture">
      <span class="part-eyebrow indigo">Part II · Developer Guide</span>
      <h2>Architecture &amp; Module Map <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="dev-architecture" aria-label="Copy link">#</button></h2>
      <div class="arch-card">{_render_architecture_svg()}</div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Module</th><th>Responsibility</th></tr></thead>
          <tbody>
            <tr><td><code>config.py</code></td><td>Environment-driven <code>pydantic-settings</code> config &amp; repo-safe DB path resolution.</td></tr>
            <tr><td><code>models.py</code></td><td>Strict Pydantic v2 schemas for books, verses, passages, search hits, and stats.</td></tr>
            <tr><td><code>text_utils.py</code></td><td><code>NFC</code> normalization, editorial marker parsing, Tamil suffix/sandhi stemmer ({len(_SUFFIX_RULES)} rules), FTS5 term quoting.</td></tr>
            <tr><td><code>books_data.py</code></td><td>Verified 75-book metadata (<code>01–39</code> OT, <code>40–48</code> DC, <code>49–75</code> NT) + bilingual aliases.</td></tr>
            <tr><td><code>reference_parser.py</code></td><td>Tamil/English/8-digit citation parser &amp; canonical formatter.</td></tr>
            <tr><td><code>etl.py</code></td><td>Idempotent read-only SQL dump parser → atomic SQLite + dual FTS5 build.</td></tr>
            <tr><td><code>db.py</code></td><td>Read-only SQLite URI opener (<code>?mode=ro</code>, <code>PRAGMA query_only=ON</code>, 64 MiB mmap).</td></tr>
            <tr><td><code>search.py</code></td><td>5-tier FTS5 engine combining <code>unicode61</code>, stemmer, and <code>trigram</code> via RRF.</td></tr>
            <tr><td><code>service.py</code></td><td>Transport-agnostic domain logic, placeholder resolution, bounded pagination.</td></tr>
            <tr><td><code>formatters.py</code></td><td>Concise Tamil/English text formatters &amp; compact <code>CallToolResult</code> builder.</td></tr>
            <tr><td><code>http_security.py</code></td><td>Host allowlist, brute-force-safe IP rate limiter, timing-safe Bearer auth, security headers.</td></tr>
            <tr><td><code>server.py</code></td><td>FastMCP wiring preserving strict <code>outputSchema</code> + Starlette <code>/healthz</code> &amp; <code>/readyz</code>.</td></tr>
            <tr><td><code>cli.py</code></td><td>CLI entrypoint (<code>stdio</code> logs strictly to <code>stderr</code>; HTTP via Uvicorn).</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- SCHEMA -->
    <section id="dev-schema">
      <h2>SQLite &amp; FTS5 Schema <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="dev-schema" aria-label="Copy link">#</button></h2>
      <div class="grid-2">
        <div class="card">
          <h3>Relational Tables</h3>
          <ul>
            <li><code>books</code> — 75 canonical books with Tamil/English names, abbreviations, counts, JSON aliases.</li>
            <li><code>entries</code> — 38,572 rows keyed uniquely by <code>(verse_id, row_type)</code>. Preserves <code>raw_txt</code> verbatim alongside <code>clean_txt</code>, <code>search_txt</code>, flags, and <code>canonical_verse_id</code>.</li>
            <li><code>metadata</code> — Engine, charset, normalization, token count, build timestamp.</li>
          </ul>
        </div>
        <div class="card">
          <h3>FTS5 Virtual Indexes</h3>
          <ul>
            <li><code>entries_fts_word</code> — External content, <code>unicode61 remove_diacritics 0</code> (preserves Tamil vowel signs &amp; pulli).</li>
            <li><code>entries_fts_trigram</code> — External content, <code>trigram</code> tokenizer for agglutinative roots &amp; substrings.</li>
            <li>Excludes <code>is_placeholder = 1</code> so English <code>"Same as above"</code> never skews BM25.</li>
          </ul>
        </div>
      </div>

      <h3>Formatting Metadata Showcase — <code>தொநூ 1:27</code> (<code>include_raw</code> + <code>include_formatting</code>)</h3>
      <div class="grid-2">
        <div class="scripture-card" style="margin:0">
          <div class="scripture-meta">
            <span class="scripture-ref">Parsed Poetry Lines (from <code>␢</code>)</span>
            <span class="pill pill-info">has_poetry = true</span>
          </div>
          {poetry_lines_html}
        </div>
        <div>
          <p class="muted" style="margin-top:0">Verbatim <code>raw_txt</code> preserved untouched in DB (no NFKC mutation):</p>
          {_render_code_block(sample_verse_fmt.verse.raw_text or "", "raw_txt")}
        </div>
      </div>
      <details class="inner-schema" style="margin-top:10px">
        <summary>Inspect full <code>VerseResponse</code> JSON with formatting metadata</summary>
        {_render_code_block(sample_fmt_json, "json")}
      </details>
    </section>

    <!-- ETL -->
    <section id="dev-etl">
      <h2>ETL &amp; Tamil Editorial Markers <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="dev-etl" aria-label="Copy link">#</button></h2>
      {_render_code_block('.venv/bin/tamil-bible-build-db --sql-path "/path/to/t_mybibleview.sql" --db-path data/tamil_bible.db', "bash", "Rebuild database atomically")}
      <div class="table-wrap">
        <table>
          <thead><tr><th>Marker</th><th>Codepoint</th><th>Meaning</th><th>Clean &amp; Search Handling</th></tr></thead>
          <tbody>
            <tr><td><code>␢</code></td><td><code>U+2422</code></td><td>Poetry / line break</td><td>Split into <code>poetry_lines[]</code>; replaced with space in search.</td></tr>
            <tr><td><code>⁽ ⁾</code></td><td><code>U+207D / 207E</code></td><td>Poetry parens</td><td>Sets <code>has_poetry=true</code>; stripped cleanly.</td></tr>
            <tr><td><code>⒫</code></td><td><code>U+24AB</code></td><td>Paragraph break</td><td>Sets <code>has_paragraph_break=true</code>; stripped.</td></tr>
            <tr><td><code>⒣</code></td><td><code>U+24A3</code></td><td>Heading separator</td><td>Split into <code>heading_parts[]</code>; joined with <code> — </code>.</td></tr>
            <tr><td><code>⒯</code></td><td><code>U+24AF</code></td><td>Inline section mark</td><td>Stripped so it never fuses with adjacent words.</td></tr>
            <tr><td><code>❮X-Y❯</code></td><td><code>U+276E / 276F</code></td><td>Merged verse range</td><td>Captured in <code>merged_range</code>; stripped.</td></tr>
            <tr><td><code>§(...)</code></td><td><code>U+00A7</code></td><td>Cross-reference</td><td>Captured in <code>cross_refs[]</code>; stripped.</td></tr>
            <tr><td><code>*</code>, <code>[a]</code>, <code>†</code></td><td>ASCII / <code>U+2020</code></td><td>Footnotes</td><td>Captured in <code>footnote_markers[]</code>; stripped.</td></tr>
            <tr><td><code>ZWNJ</code></td><td><code>U+200C</code></td><td>Zero-width non-joiner</td><td>Stripped from display and search text.</td></tr>
            <tr><td><code>ே + ா</code></td><td><code>U+0BC7 U+0BBE</code></td><td>Decomposed vowel</td><td><strong>NFC</strong> merges to <code>ோ</code> (<code>U+0BCB</code>) — fixes <code>19035027</code>.</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- ENV -->
    <section id="dev-config">
      <h2>Environment Variables <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="dev-config" aria-label="Copy link">#</button></h2>
      <p class="lead">Live-introspected from <code>tamil_bible_mcp.config.Settings</code>.</p>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Variable</th><th>Type</th><th>Default</th><th>Description</th></tr></thead>
          <tbody>{_render_env_rows()}</tbody>
        </table>
      </div>
    </section>

    <!-- SECURITY -->
    <section id="dev-security">
      <h2>HTTP Security &amp; Production Deployment <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="dev-security" aria-label="Copy link">#</button></h2>
      <div class="callout warn">
        <span class="callout-icon" aria-hidden="true">⚠️</span>
        <div>
          <strong>Before exposing beyond <code>127.0.0.1</code>:</strong> Generate a strong random <code>MCP_API_KEY</code>, configure explicit <code>MCP_ALLOWED_HOSTS</code> (never wildcards), and terminate TLS via Caddy, Nginx, or Cloudflare Tunnel.
        </div>
      </div>
      <div class="grid-3">
        <div class="card sec-card"><h4>🌐 Host Allowlist</h4><p>Blocks invalid <code>Host</code> headers with HTTP <code>403</code> to defeat DNS rebinding attacks.</p></div>
        <div class="card sec-card"><h4>⏱️ Brute-Force Rate Limit</h4><p>Valid tokens bucket by SHA-256 hash; invalid/missing tokens share caller IP before <code>401</code>.</p></div>
        <div class="card sec-card"><h4>🔐 Timing-Safe Auth</h4><p>Uses <code>secrets.compare_digest()</code> and emits <code>WWW-Authenticate: Bearer</code> on failure.</p></div>
        <div class="card sec-card"><h4>🧾 Hardened Headers</h4><p><code>nosniff</code>, <code>X-Frame-Options: DENY</code>, <code>no-referrer</code>, and <code>Cache-Control: no-store</code>.</p></div>
        <div class="card sec-card"><h4>🐳 Container Isolation</h4><p>Non-root user, <code>read_only</code> rootfs, <code>:ro</code> DB mount, <code>cap_drop: ALL</code>, <code>no-new-privileges</code>.</p></div>
        <div class="card sec-card"><h4>🩺 Safe Probes</h4><p><code>/healthz</code> &amp; <code>/readyz</code> expose zero secrets while verifying live DB connectivity.</p></div>
      </div>
      {_render_code_block(curl_auth, "bash", "Security verification smoke test")}
    </section>

    <!-- TESTING & SKILLS -->
    <section id="dev-testing">
      <h2>Testing, Quality Gates &amp; Project Skills <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="dev-testing" aria-label="Copy link">#</button></h2>
      {_render_code_block(
          ".venv/bin/pytest -v && .venv/bin/ruff check src tests && .venv/bin/mypy src\n"
          ".venv/bin/python .agents/skills/update-html-docs/scripts/build_manual.py",
          "bash",
          "Required verification & docs refresh",
      )}
      <div class="table-wrap">
        <table>
          <thead><tr><th>Rule / Skill</th><th>Path</th><th>Purpose</th></tr></thead>
          <tbody>
            <tr><td><strong>Project Rules</strong></td><td><code>AGENTS.md</code></td><td>Always-on invariants, Tamil NLP rules, MCP &amp; security standards.</td></tr>
            <tr><td><code>rebuild-tamil-bible-db</code></td><td><code>.agents/skills/rebuild-tamil-bible-db/SKILL.md</code></td><td>Rebuild &amp; verify SQLite FTS5 DB from untouched SQL dump.</td></tr>
            <tr><td><code>add-mcp-tool</code></td><td><code>.agents/skills/add-mcp-tool/SKILL.md</code></td><td>Add typed, annotated read-only tools, resources, or prompts.</td></tr>
            <tr><td><code>tune-tamil-search</code></td><td><code>.agents/skills/tune-tamil-search/SKILL.md</code></td><td>Tune NFC, markers, stemmer rules, or RRF fusion weights.</td></tr>
            <tr><td><code>deploy-tamil-bible-mcp</code></td><td><code>.agents/skills/deploy-tamil-bible-mcp/SKILL.md</code></td><td>Deploy safely via <code>stdio</code>, Streamable HTTP, or Docker.</td></tr>
            <tr><td><code>update-html-docs</code></td><td><code>.agents/skills/update-html-docs/SKILL.md</code></td><td>Regenerate this HTML manual directly from live code &amp; DB.</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- FAQ -->
    <section id="faq">
      <h2>Troubleshooting FAQ <button class="anchor-btn" type="button" data-action="copy-anchor" data-anchor="faq" aria-label="Copy link">#</button></h2>
      <details class="faq-item"><summary>SQLite database not found on startup</summary><div class="faq-body">Run <code>.venv/bin/tamil-bible-build-db</code> or pass <code>--db-path /absolute/path/to/tamil_bible.db</code>.</div></details>
      <details class="faq-item"><summary>HTTP 403 Forbidden Host behind a reverse proxy</summary><div class="faq-body">Add the public domain to <code>MCP_ALLOWED_HOSTS</code> as a comma-separated hostname list (without <code>https://</code> or port).</div></details>
      <details class="faq-item"><summary>Claude Desktop / stdio JSON parse failure</summary><div class="faq-body">Nothing may print to <code>stdout</code> in <code>stdio</code> mode. All logs must go through Python <code>logging</code> to <code>sys.stderr</code>.</div></details>
      <details class="faq-item"><summary>Changes to Tamil normalization or stemmer do not appear in search</summary><div class="faq-body">Rebuild <code>data/tamil_bible.db</code> via <code>tamil-bible-build-db</code> so <code>search_txt</code> and both FTS5 indexes are regenerated.</div></details>
    </section>

    <footer>
      <span>Tamil Bible MCP Server <strong>v{esc(__version__)}</strong> · Strictly Read-Only · Zero External Assets</span>
      <span>Generated from live code &amp; database · {esc(generated_at)}</span>
    </footer>
  </main>

  <aside class="rail" aria-label="On this page">
    <div class="rail-title">On this page</div>
    <ul class="rail-list" id="railList">
      <li><a class="rail-link" href="#overview">Introduction</a></li>
      <li><a class="rail-link" href="#testaments">Canon &amp; Corpus</a></li>
      <li><a class="rail-link" href="#user-quickstart">Connect Clients</a></li>
      <li><a class="rail-link" href="#citations">Citation Syntax</a></li>
      <li><a class="rail-link" href="#tamil-search-guide">Tamil Search</a></li>
      <li><a class="rail-link" href="#tools-reference">MCP Tools</a></li>
      <li><a class="rail-link" href="#resources-prompts">Resources &amp; Prompts</a></li>
      <li><a class="rail-link" href="#books-catalog">75-Book Reference</a></li>
      <li><a class="rail-link" href="#dev-architecture">Architecture</a></li>
      <li><a class="rail-link" href="#dev-schema">Schema &amp; FTS5</a></li>
      <li><a class="rail-link" href="#dev-etl">ETL &amp; Markers</a></li>
      <li><a class="rail-link" href="#dev-config">Env Variables</a></li>
      <li><a class="rail-link" href="#dev-security">HTTP Security</a></li>
      <li><a class="rail-link" href="#dev-testing">Tests &amp; Skills</a></li>
      <li><a class="rail-link" href="#faq">FAQ</a></li>
    </ul>
    <div class="rail-card">
      <strong>Quick Tip</strong>
      Press <code>⌘K</code> or <code>Ctrl+K</code> anywhere to jump to any section, MCP tool, or one of the 75 books.
    </div>
  </aside>
</div>

<!-- Command Palette Modal -->
<div class="modal-backdrop" id="paletteBackdrop">
  <div class="modal" role="dialog" aria-modal="true" aria-label="Quick search">
    <div class="modal-input-wrap">
      <span aria-hidden="true">🔍</span>
      <input class="modal-input" id="paletteInput" type="search" placeholder="Search sections, tools, or any of the 75 books…">
      <button class="icon-btn" type="button" data-action="close-palette">Esc</button>
    </div>
    <div class="modal-results" id="paletteResults"></div>
    <div class="modal-foot">
      <span>↑↓ navigate · Enter jump</span>
      <span>75 books · {len(tools)} tools · 14 sections</span>
    </div>
  </div>
</div>

<div class="toast" id="toast" role="status" aria-live="polite"></div>

<script id="palette-data" type="application/json">{palette_json}</script>
<script>{script_body}</script>
</body>
</html>
"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_doc, encoding="utf-8")
    return {
        "output_path": str(output_path),
        "size_bytes": output_path.stat().st_size,
        "books": len(books_resp.books),
        "tools": len(tools),
        "resources": len(resources) + len(resource_templates),
        "prompts": len(prompts),
        "total_rows": stats.total_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build HTML Developer Guide & User Manual.")
    parser.add_argument("--db-path", type=Path, default=Path("data/tamil_bible.db"))
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/developer-guide-and-user-manual.html"),
    )
    args = parser.parse_args()
    summary = asyncio.run(generate_html(args.db_path, args.output))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
