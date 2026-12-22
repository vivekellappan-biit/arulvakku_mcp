---
name: deploy-tamil-bible-mcp
description: >-
  Run, configure, containerize, and harden the Tamil Bible MCP server for
  Claude Desktop (stdio), ChatGPT and remote MCP clients (Streamable HTTP), or
  Docker Compose. Use when asked to run, deploy, configure clients for, or
  security-audit runtime deployment of tamil-bible-mcp.
---

# Deploy & Configure Tamil Bible MCP Server

## Mode 1: Local `stdio` (Claude Desktop, Cursor, Antigravity)
- Ensure `data/tamil_bible.db` exists first (see `rebuild-tamil-bible-db`).
- Run directly:
  ```bash
  uv run tamil-bible-mcp --transport stdio --db-path data/tamil_bible.db
  ```
- Client config snippet (use absolute paths so working directory differences never break startup):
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
- Verify zero non-JSON-RPC output is emitted to `stdout` (all logs go to `stderr`).

## Mode 2: Streamable HTTP (ChatGPT / Remote MCP Clients)
1. Generate a strong Bearer token (never commit it):
   ```bash
   export MCP_API_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
   ```
2. Set explicit security env vars (never leave `MCP_ALLOWED_HOSTS=*` in production):
   - `MCP_TRANSPORT=streamable-http`
   - `MCP_ALLOWED_HOSTS="127.0.0.1,localhost,<your-public-domain>"`
   - `MCP_CORS_ORIGINS="<explicit-origins-if-browser-clients-needed>"`
   - `MCP_RATE_LIMIT_REQUESTS=120`
   - `MCP_RATE_LIMIT_WINDOW_SECONDS=60`
   - `MCP_STATELESS_HTTP=true`
3. Start behind a TLS-terminating reverse proxy (Caddy, Nginx, Cloudflare Tunnel, etc.):
   ```bash
   uv run tamil-bible-mcp --transport streamable-http --host 127.0.0.1 --port 8000
   ```

## Mode 3: Docker Compose
1. Populate `.env` from `.env.example` with `MCP_API_KEY` and `MCP_ALLOWED_HOSTS`.
2. Build and launch (mounts `./data/tamil_bible.db` strictly `:ro`, drops all Linux capabilities, `read_only: true` rootfs):
   ```bash
   docker compose up --build -d
   ```

## Post-Deployment Verification
1. Liveness: `curl -sf http://127.0.0.1:8000/healthz` → `{"status":"ok",...}`
2. Readiness: `curl -sf http://127.0.0.1:8000/readyz` → confirms `books: 75`, `verses: 35588`, `headings: 2984`
3. Auth check (must return `401`):
   ```bash
   curl -i -X POST http://127.0.0.1:8000/mcp \
     -H "Content-Type: application/json" \
     -H "Accept: application/json, text/event-stream" \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
   ```
4. Authorized MCP initialize (must return `200`):
   ```bash
   curl -i -X POST http://127.0.0.1:8000/mcp \
     -H "Authorization: Bearer $MCP_API_KEY" \
     -H "Content-Type: application/json" \
     -H "Accept: application/json, text/event-stream" \
     -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"smoke","version":"1.0"}}}'
   ```
