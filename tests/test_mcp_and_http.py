"""End-to-end tests for MCP tools/resources/prompts and HTTP security middleware."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from tamil_bible_mcp.config import Settings
from tamil_bible_mcp.server import create_http_app, create_mcp_server

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "tamil_bible.db"

pytestmark = pytest.mark.skipif(
    not DB_PATH.exists(),
    reason="data/tamil_bible.db not built yet; run tamil-bible-build-db first.",
)


@pytest.mark.asyncio
async def test_mcp_tools_resources_and_prompts() -> None:
    settings = Settings(tamil_bible_db_path=DB_PATH)
    mcp = create_mcp_server(settings)

    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    assert {
        "resolve_reference",
        "get_verse",
        "get_passage",
        "get_chapter",
        "search_bible",
        "list_books",
        "get_section_headings",
        "get_random_verse",
        "get_bible_stats",
    }.issubset(tool_names)

    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False
        assert tool.outputSchema is not None

    resources = await mcp.list_resources()
    res_uris = {str(r.uri) for r in resources}
    assert "bible://books" in res_uris
    assert "bible://stats" in res_uris

    prompts = await mcp.list_prompts()
    prompt_names = {p.name for p in prompts}
    assert {"study_passage", "topic_search_ta"}.issubset(prompt_names)


def test_http_health_auth_host_and_rate_limit() -> None:
    settings = Settings(
        tamil_bible_db_path=DB_PATH,
        mcp_transport="streamable-http",
        mcp_api_key="test-secret-token",
        mcp_allowed_hosts="testserver,localhost",
        mcp_rate_limit_requests=3,
        mcp_rate_limit_window_seconds=60,
    )
    app = create_http_app(settings)
    with TestClient(app) as client:
        # Health & readiness probes are exempt from auth and return security headers
        h = client.get("/healthz")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"
        assert h.headers["x-content-type-options"] == "nosniff"
        assert h.headers["x-frame-options"] == "DENY"

        r = client.get("/readyz")
        assert r.status_code == 200
        assert r.json()["books"] == 75

        # Forbidden Host header rejected (DNS rebinding protection)
        bad_host = client.get("/healthz", headers={"Host": "evil.example.com"})
        assert bad_host.status_code == 403

        # Missing/wrong Bearer token rejected
        unauth = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert unauth.status_code == 401

        wrong = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "Authorization": "Bearer wrong-token",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert wrong.status_code == 401

        # Authorized MCP Streamable HTTP call succeeds
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0.0"},
            },
        }
        headers = {
            "Authorization": "Bearer test-secret-token",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        ok = client.post("/mcp", json=init_payload, headers=headers)
        assert ok.status_code == 200
        assert "Tamil Bible" in ok.text or json.loads(ok.text)["result"]["serverInfo"]["name"]

        # Authorized MCP Streamable HTTP get_verse returns concise text + compact structured JSON
        verse_call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_verse", "arguments": {"reference": "யோவா 3:16"}},
        }
        v_resp = client.post("/mcp", json=verse_call, headers=headers)
        assert v_resp.status_code == 200
        sse_line = next(line for line in v_resp.text.splitlines() if line.startswith("data: "))
        payload = json.loads(sse_line.removeprefix("data: "))
        result = payload["result"]
        assert result["isError"] is False
        # content[0].text is concise human-readable Tamil (not duplicated JSON)
        text_content = result["content"][0]["text"]
        assert "யோவா 3:16" in text_content
        assert "இயேசுவும் நிக்கதேமும்" in text_content
        assert not text_content.lstrip().startswith("{")
        # structuredContent omits unrequested None fields and empty context lists
        sc = result["structuredContent"]
        assert "context_before" not in sc
        assert "context_after" not in sc
        verse_obj = sc["verse"]
        assert "raw_text" not in verse_obj
        assert "formatting" not in verse_obj
        assert "merged_from" not in verse_obj

        # Exhaust rate limit: key is per-Bearer-token when present, per-IP otherwise.
        # Send 3 requests with the same valid token (2 already used above).
        r3 = client.post("/mcp", json=init_payload, headers=headers)
        assert r3.status_code == 200
        limited = client.post("/mcp", json=init_payload, headers=headers)
        assert limited.status_code == 429
        assert "retry-after" in limited.headers
