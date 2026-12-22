"""FastMCP server definition exposing the Tamil Catholic Bible over MCP."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.session import ServerSession
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import BaseModel, Field
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tamil_bible_mcp import __version__
from tamil_bible_mcp.config import Settings, get_settings
from tamil_bible_mcp.formatters import (
    build_tool_result,
    format_books_response,
    format_chapter_response,
    format_entry_line,
    format_headings_response,
    format_passage_response,
    format_resolved_reference,
    format_search_response,
    format_stats_response,
    format_verse_response,
)
from tamil_bible_mcp.http_security import SecurityMiddleware, SlidingWindowRateLimiter
from tamil_bible_mcp.models import (
    BibleEntry,
    BibleStatsResponse,
    BooksResponse,
    ChapterResponse,
    HeadingsResponse,
    PassageResponse,
    ResolvedReference,
    RowType,
    SearchMode,
    SearchResponse,
    Testament,
    VerseResponse,
)
from tamil_bible_mcp.service import TamilBibleService

logger = logging.getLogger(__name__)

_MAX_OFFSET = 50_000
_READONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


@dataclass
class AppContext:
    service: TamilBibleService
    settings: Settings


AppCtx = Context[ServerSession, AppContext, Any]


def _get_service(ctx: AppCtx) -> TamilBibleService:
    return ctx.request_context.lifespan_context.service


def _attach_output_schema(mcp: FastMCP, tool_name: str, model_cls: type[BaseModel]) -> None:
    """Preserve strict JSON outputSchema while returning compact CallToolResult."""
    tool = mcp._tool_manager.get_tool(tool_name)
    if tool is not None:
        tool.fn_metadata.output_model = model_cls
        tool.fn_metadata.output_schema = model_cls.model_json_schema(by_alias=True)
        tool.fn_metadata.wrap_output = False
        tool.output_schema = tool.fn_metadata.output_schema


def create_mcp_server(settings: Settings | None = None) -> FastMCP:
    """Create and configure the FastMCP Tamil Bible server instance."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def app_lifespan(_server: FastMCP) -> AsyncIterator[AppContext]:
        db_path = cfg.resolve_db_path()
        logger.info("Opening read-only Tamil Bible DB at %s", db_path)
        service = TamilBibleService(db_path)
        shared_service_ref[0] = service
        try:
            yield AppContext(service=service, settings=cfg)
        finally:
            shared_service_ref[0] = None
            logger.info("Closing Tamil Bible DB connection")
            service.close()

    # Disable FastMCP's built-in Host check when we wrap with our own SecurityMiddleware
    # so Docker/proxy/custom host allowlists behave consistently.
    transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)

    mcp = FastMCP(
        name="Tamil Bible (திருவிவிலியம்)",
        instructions=(
            "Read-only MCP server for the 75-book Tamil Catholic Bible "
            "(திருவிவிலியம் - பொது மொழிபெயர்ப்பு: Old Testament, Deuterocanonical books, "
            "and New Testament). Accepts both Tamil and English book names/abbreviations "
            "(e.g., 'மத் 5:3-12', 'தொநூ 1:1', 'John 3:16', 'Psalm 23', '01001001'). "
            "For Tamil keyword searches, use `search_bible` with mode='auto' to fuse "
            "exact, phrase, prefix, morphological stem, and character trigram matches."
        ),
        stateless_http=cfg.mcp_stateless_http,
        streamable_http_path=cfg.mcp_http_path,
        lifespan=app_lifespan,
        transport_security=transport_security,
    )

    # ------------------------------------------------------------------
    # TOOLS (9 read-only, strictly typed, annotated)
    # ------------------------------------------------------------------

    @mcp.tool(
        name="resolve_reference",
        title="Resolve Bible Reference",
        description=(
            "Parse a Tamil, English, or 8-digit numeric Bible citation into canonical "
            "book/chapter/verse coordinates (e.g., 'மத் 5:3-12', 'தொநூ 1:1', '1 Cor 13:4-8', "
            "'Psalm 23', '01001001')."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def resolve_reference_tool(
        reference: Annotated[
            str,
            Field(min_length=1, max_length=100, description="Tamil, English, or numeric citation."),
        ],
        ctx: AppCtx,
    ) -> CallToolResult:
        res = _get_service(ctx).resolve_reference(reference)
        return build_tool_result(res, format_resolved_reference(res))

    _attach_output_schema(mcp, "resolve_reference", ResolvedReference)

    @mcp.tool(
        name="get_verse",
        title="Get Single Verse",
        description=(
            "Retrieve a single Tamil Bible verse by reference (e.g., 'யோவா 3:16', 'Gen 1:1', "
            "'49005003'). Returns clean NFC-normalized Tamil text by default, with optional "
            "neighboring context, raw dump text, and structured formatting metadata."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def get_verse_tool(
        reference: Annotated[
            str,
            Field(min_length=1, max_length=100, description="Verse citation or 8-digit verse_id."),
        ],
        ctx: AppCtx,
        context_before: Annotated[
            int,
            Field(ge=0, le=5, description="Number of preceding verses to include (0-5)."),
        ] = 0,
        context_after: Annotated[
            int,
            Field(ge=0, le=5, description="Number of following verses to include (0-5)."),
        ] = 0,
        include_raw: Annotated[
            bool,
            Field(description="Include verbatim raw_txt with original inline markers."),
        ] = False,
        include_formatting: Annotated[
            bool,
            Field(description="Include poetry lines, paragraph breaks, footnotes, and cross-refs."),
        ] = False,
    ) -> CallToolResult:
        res = _get_service(ctx).get_verse(
            reference,
            context_before=context_before,
            context_after=context_after,
            include_raw=include_raw,
            include_formatting=include_formatting,
        )
        return build_tool_result(res, format_verse_response(res))

    _attach_output_schema(mcp, "get_verse", VerseResponse)

    @mcp.tool(
        name="get_passage",
        title="Get Bible Passage",
        description=(
            "Retrieve a verse range or chapter passage (e.g., 'மத் 5:3-12', 'Psalm 23:1-6', "
            "'1 Cor 13'). Deduplicates merged 'Same as above' verses automatically."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def get_passage_tool(
        reference: Annotated[
            str,
            Field(min_length=1, max_length=100, description="Passage or verse range citation."),
        ],
        ctx: AppCtx,
        include_headings: Annotated[
            bool,
            Field(description="Include interleaved section headings (type='T')."),
        ] = True,
        include_raw: Annotated[
            bool,
            Field(description="Include verbatim raw_txt from source dump."),
        ] = False,
        include_formatting: Annotated[
            bool,
            Field(description="Include structured editorial metadata."),
        ] = False,
    ) -> CallToolResult:
        res = _get_service(ctx).get_passage(
            reference,
            include_headings=include_headings,
            include_raw=include_raw,
            include_formatting=include_formatting,
        )
        return build_tool_result(res, format_passage_response(res))

    _attach_output_schema(mcp, "get_passage", PassageResponse)

    @mcp.tool(
        name="get_chapter",
        title="Get Full Chapter",
        description=(
            "Retrieve an entire chapter with section headings interleaved in reading order. "
            "Supports Tamil/English book names, abbreviations, or numeric book IDs (1-75). "
            "Sirach prologue is chapter 0."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def get_chapter_tool(
        book: Annotated[
            str,
            Field(
                min_length=1,
                max_length=60,
                description="Book name, abbreviation, code, or ID (e.g. 'திபா', 'Ps', '19').",
            ),
        ],
        chapter: Annotated[
            int,
            Field(ge=0, le=150, description="Chapter number (0 only for Sirach prologue)."),
        ],
        ctx: AppCtx,
        include_headings: Annotated[
            bool,
            Field(description="Include section headings interleaved in order."),
        ] = True,
        include_raw: Annotated[
            bool,
            Field(description="Include verbatim raw_txt."),
        ] = False,
        include_formatting: Annotated[
            bool,
            Field(description="Include structured editorial metadata."),
        ] = False,
        offset: Annotated[
            int, Field(ge=0, le=_MAX_OFFSET, description="Pagination offset (0-50000).")
        ] = 0,
        limit: Annotated[
            int, Field(ge=1, le=250, description="Max entries to return (1-250).")
        ] = 100,
    ) -> CallToolResult:
        res = _get_service(ctx).get_chapter(
            book,
            chapter,
            include_headings=include_headings,
            include_raw=include_raw,
            include_formatting=include_formatting,
            offset=offset,
            limit=limit,
        )
        return build_tool_result(res, format_chapter_response(res))

    _attach_output_schema(mcp, "get_chapter", ChapterResponse)

    @mcp.tool(
        name="search_bible",
        title="Search Tamil Bible",
        description=(
            "Search the Tamil Bible using a multi-tier FTS5 engine designed for Tamil "
            "agglutinative morphology. Mode 'auto' fuses exact, phrase, prefix, "
            "rule-based Tamil stem, and character trigram matches via Reciprocal Rank Fusion "
            "(e.g., searching 'கடவுள்' also finds 'கடவுளின்', 'கடவுளுக்கு', 'கடவுளாகிய')."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def search_bible_tool(
        query: Annotated[
            str,
            Field(min_length=1, max_length=200, description="Tamil word or phrase to search."),
        ],
        ctx: AppCtx,
        mode: Annotated[
            SearchMode,
            Field(description="Search strategy: auto, exact, phrase, prefix, stem, or trigram."),
        ] = "auto",
        book: Annotated[
            str | None,
            Field(description="Optional book filter (name, abbreviation, code, or ID)."),
        ] = None,
        testament: Annotated[
            Testament | None,
            Field(description="Optional testament filter: OT, DC, or NT."),
        ] = None,
        row_type: Annotated[
            RowType | None,
            Field(description="Optional filter: 'V' (verses only) or 'T' (headings only)."),
        ] = None,
        offset: Annotated[
            int, Field(ge=0, le=_MAX_OFFSET, description="Pagination offset (0-50000).")
        ] = 0,
        limit: Annotated[int, Field(ge=1, le=50, description="Results per page (1-50).")] = 15,
        include_raw: Annotated[
            bool,
            Field(description="Include verbatim raw_txt in hits."),
        ] = False,
        include_formatting: Annotated[
            bool,
            Field(description="Include structured formatting metadata in hits."),
        ] = False,
    ) -> CallToolResult:
        res = _get_service(ctx).search(
            query,
            mode=mode,
            book_ref=book,
            testament=testament,
            row_type=row_type,
            offset=offset,
            limit=limit,
            include_raw=include_raw,
            include_formatting=include_formatting,
        )
        return build_tool_result(res, format_search_response(res))

    _attach_output_schema(mcp, "search_bible", SearchResponse)

    @mcp.tool(
        name="list_books",
        title="List Bible Books",
        description=(
            "List all 75 books of the Tamil Catholic Bible (39 OT, 9 Deuterocanonical, 27 NT) "
            "with Tamil/English names, abbreviations, aliases, and chapter/verse counts."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def list_books_tool(
        ctx: AppCtx,
        testament: Annotated[
            Testament | None,
            Field(description="Optional filter: OT, DC, or NT."),
        ] = None,
    ) -> CallToolResult:
        res = _get_service(ctx).list_books(testament=testament)
        return build_tool_result(res, format_books_response(res))

    _attach_output_schema(mcp, "list_books", BooksResponse)

    @mcp.tool(
        name="get_section_headings",
        title="Browse or Search Section Headings",
        description=(
            "Browse pericope/section titles (type='T') for a book or testament, or search "
            "headings in Tamil to discover outlines and topical passages."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def get_section_headings_tool(
        ctx: AppCtx,
        book: Annotated[
            str | None,
            Field(description="Optional book filter (name, abbreviation, code, or ID)."),
        ] = None,
        testament: Annotated[
            Testament | None,
            Field(description="Optional testament filter: OT, DC, or NT."),
        ] = None,
        query: Annotated[
            str | None,
            Field(max_length=200, description="Optional Tamil search term for heading text."),
        ] = None,
        offset: Annotated[
            int, Field(ge=0, le=_MAX_OFFSET, description="Pagination offset (0-50000).")
        ] = 0,
        limit: Annotated[int, Field(ge=1, le=150, description="Max headings (1-150).")] = 50,
    ) -> CallToolResult:
        res = _get_service(ctx).get_section_headings(
            book_ref=book,
            testament=testament,
            query=query,
            offset=offset,
            limit=limit,
        )
        return build_tool_result(res, format_headings_response(res))

    _attach_output_schema(mcp, "get_section_headings", HeadingsResponse)

    @mcp.tool(
        name="get_random_verse",
        title="Get Random Verse",
        description=(
            "Return a random meaningful Tamil Bible verse (skips merged placeholders and "
            "fragments). Optionally filter by testament or book."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def get_random_verse_tool(
        ctx: AppCtx,
        book: Annotated[
            str | None,
            Field(description="Optional book filter (name, abbreviation, code, or ID)."),
        ] = None,
        testament: Annotated[
            Testament | None,
            Field(description="Optional testament filter: OT, DC, or NT."),
        ] = None,
        include_raw: Annotated[
            bool,
            Field(description="Include verbatim raw_txt."),
        ] = False,
        include_formatting: Annotated[
            bool,
            Field(description="Include structured formatting metadata."),
        ] = False,
    ) -> CallToolResult:
        res = _get_service(ctx).get_random_verse(
            book_ref=book,
            testament=testament,
            include_raw=include_raw,
            include_formatting=include_formatting,
        )
        return build_tool_result(res, format_entry_line(res))

    _attach_output_schema(mcp, "get_random_verse", BibleEntry)

    @mcp.tool(
        name="get_bible_stats",
        title="Get Bible Database Stats",
        description=(
            "Return corpus metadata, canon counts (OT/DC/NT), encoding and Unicode "
            "normalization details, unique Tamil token count, and search capabilities."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def get_bible_stats_tool(
        ctx: AppCtx,
    ) -> CallToolResult:
        res = _get_service(ctx).get_stats()
        return build_tool_result(res, format_stats_response(res))

    _attach_output_schema(mcp, "get_bible_stats", BibleStatsResponse)

    # ------------------------------------------------------------------
    # RESOURCES (4 read-only URI resources)
    # ------------------------------------------------------------------

    shared_service_ref: list[TamilBibleService | None] = [None]

    def _borrow_service() -> tuple[TamilBibleService, bool]:
        if shared_service_ref[0] is not None:
            return shared_service_ref[0], False
        return TamilBibleService(cfg.resolve_db_path()), True

    @mcp.resource(
        "bible://books",
        name="books_catalog",
        title="Tamil Bible 75-Book Catalog",
        description="Complete canonical list of all 75 books with Tamil/English metadata.",
        mime_type="application/json",
    )
    def books_resource() -> str:
        svc, owned = _borrow_service()
        try:
            return svc.list_books().model_dump_json(indent=2)
        finally:
            if owned:
                svc.close()

    @mcp.resource(
        "bible://stats",
        name="bible_stats",
        title="Tamil Bible Database Statistics",
        description="Corpus statistics, encoding notes, and search capabilities.",
        mime_type="application/json",
    )
    def stats_resource() -> str:
        svc, owned = _borrow_service()
        try:
            return svc.get_stats().model_dump_json(indent=2)
        finally:
            if owned:
                svc.close()

    @mcp.resource(
        "bible://book/{book_ref}/chapter/{chapter}",
        name="chapter_view",
        title="Tamil Bible Chapter",
        description="JSON reading view for a chapter including section headings.",
        mime_type="application/json",
    )
    def chapter_resource(book_ref: str, chapter: int) -> str:
        if not book_ref or len(book_ref) > 60:
            raise ValueError("book_ref must be between 1 and 60 characters.")
        if chapter < 0 or chapter > 150:
            raise ValueError("chapter must be between 0 and 150.")
        svc, owned = _borrow_service()
        try:
            return svc.get_chapter(book_ref, chapter, limit=250).model_dump_json(indent=2)
        finally:
            if owned:
                svc.close()

    @mcp.resource(
        "bible://verse/{verse_id}",
        name="verse_view",
        title="Tamil Bible Verse",
        description="Single verse resource keyed by 8-digit BBCCCVVV verse_id.",
        mime_type="application/json",
    )
    def verse_resource(verse_id: str) -> str:
        if not verse_id or len(verse_id) > 100:
            raise ValueError("verse_id must be between 1 and 100 characters.")
        svc, owned = _borrow_service()
        try:
            return svc.get_verse(verse_id, include_formatting=True).model_dump_json(indent=2)
        finally:
            if owned:
                svc.close()

    # ------------------------------------------------------------------
    # PROMPTS (2 guided study prompts)
    # ------------------------------------------------------------------

    @mcp.prompt(
        name="study_passage",
        title="Study a Tamil Bible Passage",
        description="Guided expository study workflow for a Tamil Bible passage.",
    )
    def study_passage_prompt(reference: str) -> str:
        return (
            f"Use `get_passage` (with `include_formatting=true`) for '{reference}' from the "
            "Tamil Catholic Bible (திருவிவிலியம்). Present:\n"
            "1. The exact Tamil text with section heading(s) and canonical citation.\n"
            "2. Key Tamil theological terms appearing in the passage.\n"
            "3. Related cross-references mentioned in formatting metadata (if any) — "
            "look them up using `get_verse` or `get_passage`.\n"
            "4. A clear, concise summary in both Tamil and English."
        )

    @mcp.prompt(
        name="topic_search_ta",
        title="Tamil Topical Bible Study",
        description="Multi-angle Tamil morphological search workflow for a theme or keyword.",
    )
    def topic_search_prompt(topic_tamil: str) -> str:
        return (
            f"Conduct a thorough topical study in the Tamil Catholic Bible for '{topic_tamil}':\n"
            "1. Call `search_bible` with mode='auto' across the whole Bible (limit=20).\n"
            "2. Call `get_section_headings` with query to locate major pericopes on this theme.\n"
            "3. Compare appearances across Old Testament (OT), Deuterocanonical (DC), and "
            "New Testament (NT) using the `testament` filter.\n"
            "4. Synthesize the findings with exact Tamil citations and short quoted snippets."
        )

    return mcp


def create_http_app(settings: Settings | None = None) -> Starlette:
    """Build hardened Starlette ASGI app wrapping Streamable HTTP MCP transport."""
    cfg = settings or get_settings()
    mcp = create_mcp_server(cfg)
    mcp_asgi = mcp.streamable_http_app()

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    ready_service_ref: list[TamilBibleService | None] = [None]

    async def readyz(_request: Request) -> JSONResponse:
        try:
            svc = ready_service_ref[0]
            if svc is None:
                svc = TamilBibleService(cfg.resolve_db_path())
                ready_service_ref[0] = svc
            ok = svc.ping()
            if not ok:
                return JSONResponse(
                    {"status": "not_ready", "reason": "book_count_mismatch"},
                    status_code=503,
                )
            stats = svc.get_stats()
            return JSONResponse(
                {
                    "status": "ready",
                    "version": __version__,
                    "books": stats.book_count,
                    "verses": stats.verse_rows,
                    "headings": stats.heading_rows,
                }
            )
        except Exception:
            logger.exception("Readiness check failed")
            return JSONResponse(
                {"status": "not_ready", "reason": "database_unavailable"},
                status_code=503,
            )

    @asynccontextmanager
    async def http_lifespan(app: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            try:
                yield
            finally:
                svc = ready_service_ref[0]
                ready_service_ref[0] = None
                if svc is not None:
                    svc.close()

    app = Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/readyz", readyz, methods=["GET"]),
            *mcp_asgi.routes,
        ],
        lifespan=http_lifespan,
    )

    limiter = SlidingWindowRateLimiter(
        max_requests=cfg.mcp_rate_limit_requests,
        window_seconds=cfg.mcp_rate_limit_window_seconds,
    )
    app.add_middleware(
        SecurityMiddleware,
        api_key=cfg.mcp_api_key,
        allowed_hosts=cfg.allowed_hosts_list,
        allowed_origins=cfg.cors_origins_list,
        rate_limiter=limiter,
    )

    if cfg.cors_origins_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins_list,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Mcp-Session-Id", "Last-Event-Id"],
            expose_headers=["Mcp-Session-Id"],
        )

    return app
