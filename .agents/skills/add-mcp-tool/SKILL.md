---
name: add-mcp-tool
description: >-
  Add a new read-only MCP tool, resource, or prompt to the Tamil Bible MCP
  server following the repository's layered architecture, strict Pydantic v2
  models, ToolAnnotations, and test conventions. Use when asked to expose a new
  Bible query, study feature, resource URI, or prompt via MCP.
---

# Add a Read-Only MCP Tool, Resource, or Prompt

Follow the repository's strict separation between domain logic and MCP transport wiring.

## Steps

1. **Define Pydantic schemas** in `src/tamil_bible_mcp/models.py`:
   - Reuse existing models (`BibleEntry`, `BookInfo`, `ResolvedReference`, `SearchHit`, etc.) wherever possible.
   - Use `Literal` types (`Testament`, `RowType`, `SearchMode`) and explicit `Field(...)` bounds for any new input/output fields.

2. **Implement domain logic** in `src/tamil_bible_mcp/service.py`:
   - Keep `TamilBibleService` transport-agnostic with zero MCP imports.
   - Use parameterized SQL (`?` placeholders) against the read-only connection only.
   - Cap pagination/range limits defensively (e.g., `max_limit <= 250`) to prevent oversized LLM payloads.
   - Respect `is_placeholder = 1` resolution (`_resolve_placeholder_row`) and optional `include_raw` / `include_formatting` flags.
   - Resolve book/citation inputs through `resolve_book()` or `parse_reference()`.

3. **Register on FastMCP** in `src/tamil_bible_mcp/server.py`:
   - Wire a thin handler that delegates to `_get_service(ctx).<method>(...)`.
   - Use `AppCtx` for context typing so `mypy --strict` passes.
   - Annotate every input with `Annotated[..., Field(...)]` including concise descriptions and bounds (`min_length`, `max_length`, `ge`, `le`).
   - Always pass `annotations=_READONLY_ANNOTATIONS` (`readOnlyHint=True`, `destructiveHint=False`, `idempotentHint=True`, `openWorldHint=False`).
   - Write clear LLM-facing docstrings/descriptions explaining accepted Tamil & English inputs.
   - Never print to `stdout`; use `logger` (configured to `stderr`).

4. **Update tests and docs**:
   - Add service tests in `tests/test_database_and_service.py`.
   - Add the new tool/resource/prompt name to `tests/test_mcp_and_http.py`.
   - Add a row to the MCP Surface table in `README.md`.

5. **Verify everything**:
   ```bash
   .venv/bin/pytest -v && .venv/bin/ruff check src tests && .venv/bin/mypy src
   ```
