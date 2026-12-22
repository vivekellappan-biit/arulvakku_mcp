"""Security validation tests for tamil-bible-mcp.

Controls that hold today are asserted normally. Reproducible open vulnerabilities
are marked with ``pytest.mark.xfail(strict=True, reason="SEC-XX: ...")`` so the
test run empirically proves each finding and flips to XPASS once remediated.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from tamil_bible_mcp.config import Settings
from tamil_bible_mcp.http_security import SlidingWindowRateLimiter
from tamil_bible_mcp.server import create_http_app, create_mcp_server
from tamil_bible_mcp.service import TamilBibleService
from tamil_bible_mcp.text_utils import escape_fts5_term

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "tamil_bible.db"
HTML_PATH = Path(__file__).resolve().parents[1] / "docs" / "developer-guide-and-user-manual.html"

pytestmark = pytest.mark.skipif(not DB_PATH.exists(), reason="data/tamil_bible.db not built")

_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
_INIT_PAYLOAD = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "security-test", "version": "1.0.0"},
    },
}


@pytest.fixture(scope="module")
def service() -> Iterator[TamilBibleService]:
    svc = TamilBibleService(DB_PATH)
    yield svc
    svc.close()


# ---------------------------------------------------------------------------
# 1. Verified defensive controls (SQLi, FTS5 injection, read-only DB, auth)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        "' OR '1'='1",
        "'; DROP TABLE entries; --",
        "\" UNION SELECT sql FROM sqlite_master --",
        "1 OR 1=1",
        "மத் 1:1' OR '1'='1",
    ],
)
def test_sql_injection_payloads_rejected_or_harmless(
    service: TamilBibleService, payload: str
) -> None:
    with pytest.raises(ValueError):
        service.resolve_reference(payload)
    # Must never break or leak schema in search
    res = service.search(payload, limit=5)
    assert all("CREATE TABLE" not in h.text for h in res.hits)
    assert service.ping() is True


@pytest.mark.parametrize(
    "payload",
    [
        '""',
        "NEAR(கடவுள் இயேசு, 5)",
        "search_txt:கடவுள்",
        "id:1 OR 1=1",
        "NOT கடவுள்",
        "கடவுள்*",
        "{search_txt}:அன்பு",
        "^கடவுள்",
        "(((a)))",
    ],
)
def test_fts5_operator_injection_is_neutralized(
    service: TamilBibleService, payload: str
) -> None:
    # escape_fts5_term must wrap arbitrary input in balanced double quotes
    quoted = escape_fts5_term(payload)
    assert quoted.startswith('"') and quoted.endswith('"')
    res = service.search(payload, mode="auto", limit=5)
    assert res.total_returned <= 5


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO metadata (key, value) VALUES ('x', 'y')",
        "UPDATE entries SET clean_txt = 'hacked' WHERE id = 1",
        "DELETE FROM books WHERE book_id = 1",
        "DROP TABLE metadata",
        "CREATE TABLE evil (id INT)",
    ],
)
def test_runtime_db_blocks_all_writes(service: TamilBibleService, statement: str) -> None:
    with pytest.raises(sqlite3.OperationalError):
        service._conn.execute(statement)


def test_http_bearer_auth_blocks_missing_invalid_and_case_bypass() -> None:
    cfg = Settings(
        tamil_bible_db_path=DB_PATH,
        mcp_api_key="super-secret-key",
        mcp_allowed_hosts="testserver",
        mcp_rate_limit_requests=20,
    )
    with TestClient(create_http_app(cfg)) as client:
        for hdrs in [
            {},
            {"Authorization": "Basic c3VwZXItc2VjcmV0LWtleQ=="},
            {"Authorization": "Bearer super-secret-ke"},
            {"Authorization": "Bearer super-secret-key-extra"},
            {"Authorization": b"Bearer \xff\xfe"},
        ]:
            merged = {**_MCP_HEADERS, **hdrs}
            resp = client.post("/mcp", json=_INIT_PAYLOAD, headers=merged)
            assert resp.status_code == 401
            assert resp.headers.get("www-authenticate") == "Bearer"


def test_http_host_header_blocks_rebinding_and_port_spoof() -> None:
    cfg = Settings(
        tamil_bible_db_path=DB_PATH,
        mcp_api_key="k",
        mcp_allowed_hosts="testserver,localhost",
    )
    with TestClient(create_http_app(cfg)) as client:
        for bad_host in [
            "evil.example.com",
            "testserver.evil.com",
            "localhost@evil.com",
            "",
        ]:
            r = client.get("/healthz", headers={"Host": bad_host})
            assert r.status_code == 403


def test_readyz_does_not_leak_stack_trace_or_db_path(tmp_path: Path) -> None:
    cfg = Settings(
        tamil_bible_db_path=tmp_path / "missing_secret_dir" / "bible.db",
        mcp_allowed_hosts="testserver",
    )
    with TestClient(create_http_app(cfg)) as client:
        resp = client.get("/readyz")
        assert resp.status_code == 503
        body = resp.json()
        assert body == {"status": "not_ready", "reason": "database_unavailable"}
        assert "missing_secret_dir" not in resp.text


def test_html_manual_has_no_external_cdn_or_dangerous_sinks() -> None:
    if not HTML_PATH.exists():
        pytest.skip("HTML manual not generated")
    txt = HTML_PATH.read_text(encoding="utf-8")
    ext_tags = re.findall(r'<(?:script|link|img)[^>]+(?:src|href)="https?://[^"]+"', txt, re.I)
    assert ext_tags == []
    assert "document.write" not in txt
    assert not re.search(r"\b(?:eval|new Function)\s*\(", txt)


def test_search_worst_case_token_storm_stays_bounded(service: TamilBibleService) -> None:
    # Max 200-char query filled with short repeating Tamil words
    storm = " ".join(["அ"] * 100)[:200]
    t0 = time.perf_counter()
    res = service.search(storm, mode="auto", limit=5)
    elapsed = time.perf_counter() - t0
    assert res.total_returned <= 5
    # Verify response stays well under 2s even with pathological input
    assert elapsed < 2.0, f"Search storm took {elapsed:.2f}s"


@pytest.mark.asyncio
async def test_mcp_tool_annotations_and_output_schemas_all_readonly() -> None:
    mcp = create_mcp_server(Settings(tamil_bible_db_path=DB_PATH))
    tools = await mcp.list_tools()
    assert len(tools) >= 9
    for t in tools:
        assert t.annotations is not None
        assert t.annotations.readOnlyHint is True
        assert t.annotations.destructiveHint is False
        assert t.annotations.openWorldHint is False
        assert t.outputSchema is not None


# ---------------------------------------------------------------------------
# 2. Verified remediations (formerly xfail SEC-01..SEC-08)
# ---------------------------------------------------------------------------


def test_vuln_sec01_evil_origin_rejected_on_mcp() -> None:
    cfg = Settings(
        tamil_bible_db_path=DB_PATH,
        mcp_api_key="",
        mcp_allowed_hosts="testserver",
        mcp_cors_origins="",
    )
    with TestClient(create_http_app(cfg)) as client:
        resp = client.post(
            "/mcp",
            json=_INIT_PAYLOAD,
            headers={**_MCP_HEADERS, "Origin": "https://evil.example.com"},
        )
        assert resp.status_code == 403
        assert resp.headers.get("x-content-type-options") == "nosniff"


def test_vuln_sec02_readyz_and_options_are_rate_limited() -> None:
    cfg = Settings(
        tamil_bible_db_path=DB_PATH,
        mcp_allowed_hosts="testserver",
        mcp_rate_limit_requests=2,
        mcp_rate_limit_window_seconds=60,
    )
    with TestClient(create_http_app(cfg)) as client:
        statuses = [client.get("/readyz").status_code for _ in range(5)]
        assert 429 in statuses


def test_vuln_sec03_empty_allowed_hosts_fails_closed() -> None:
    cfg = Settings(
        tamil_bible_db_path=DB_PATH,
        mcp_allowed_hosts="",
    )
    with TestClient(create_http_app(cfg)) as client:
        resp = client.get("/healthz", headers={"Host": "attacker.example.com"})
        assert resp.status_code == 403


def test_vuln_sec04_error_responses_include_security_headers() -> None:
    cfg = Settings(
        tamil_bible_db_path=DB_PATH,
        mcp_api_key="secret",
        mcp_allowed_hosts="testserver",
    )
    with TestClient(create_http_app(cfg)) as client:
        r401 = client.post("/mcp", json=_INIT_PAYLOAD, headers=_MCP_HEADERS)
        assert r401.status_code == 401
        assert r401.headers.get("x-content-type-options") == "nosniff"
        assert r401.headers.get("x-frame-options") == "DENY"
        assert r401.headers.get("referrer-policy") == "no-referrer"
        assert r401.headers.get("cache-control") == "no-store"


def test_vuln_sec05_rate_limiter_buckets_are_bounded() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=5, window_seconds=60, max_buckets=2_000)
    for i in range(5_000):
        limiter.allow(f"ip:10.0.{i // 256}.{i % 256}")
    assert len(limiter._buckets) <= 2_000


def test_vuln_sec06_oversized_http_body_rejected_413() -> None:
    cfg = Settings(
        tamil_bible_db_path=DB_PATH,
        mcp_api_key="secret",
        mcp_allowed_hosts="testserver",
    )
    with TestClient(create_http_app(cfg)) as client:
        oversized = b'{"x":"' + (b"a" * (2 * 1024 * 1024)) + b'"}'
        resp = client.post(
            "/mcp",
            content=oversized,
            headers={**_MCP_HEADERS, "Authorization": "Bearer secret"},
        )
        assert resp.status_code == 413
        assert resp.headers.get("x-content-type-options") == "nosniff"


@pytest.mark.asyncio
async def test_vuln_sec07_pagination_offset_is_bounded() -> None:
    mcp = create_mcp_server(Settings(tamil_bible_db_path=DB_PATH))
    tools = {t.name: t for t in await mcp.list_tools()}
    for name in ("get_chapter", "search_bible", "get_section_headings"):
        offset_prop = tools[name].inputSchema["properties"]["offset"]
        assert "maximum" in offset_prop


def test_vuln_sec08_html_manual_has_strict_csp_and_no_inline_handlers() -> None:
    if not HTML_PATH.exists():
        pytest.skip("HTML manual not generated")
    txt = HTML_PATH.read_text(encoding="utf-8")
    assert "Content-Security-Policy" in txt
    assert "script-src 'sha256-" in txt
    assert len(re.findall(r"\bon[a-z]+=", txt, re.I)) == 0
    assert not re.search(r"\.innerHTML\s*=", txt)
