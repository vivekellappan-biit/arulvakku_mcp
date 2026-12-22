"""Production HTTP middleware: Host/Origin checks, body limit, rate limit, Bearer auth."""

from __future__ import annotations

import collections
import hashlib
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message

_AUTH_EXEMPT_PATHS = frozenset({"/healthz", "/readyz"})
_RATE_LIMIT_EXEMPT_PATHS = frozenset({"/healthz"})
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_DEFAULT_MAX_BUCKETS = 2048
_DEFAULT_MAX_BODY_BYTES = 128 * 1024  # 128 KiB


def _apply_security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def _error_response(
    error: str,
    message: str,
    status_code: int,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    resp = JSONResponse(
        {"error": error, "message": message},
        status_code=status_code,
        headers=headers,
    )
    return _apply_security_headers(resp)  # type: ignore[return-value]


class SlidingWindowRateLimiter:
    """Thread-safe, memory-bounded sliding-window rate limiter keyed by client identity."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: int,
        *,
        max_buckets: int = _DEFAULT_MAX_BUCKETS,
    ) -> None:
        self._max_requests = max_requests
        self._window = float(window_seconds)
        self._max_buckets = max(1, max_buckets)
        self._buckets: collections.OrderedDict[str, collections.deque[float]] = (
            collections.OrderedDict()
        )
        self._lock = threading.Lock()
        self._last_gc = time.monotonic()

    def allow(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self._window
        with self._lock:
            # Periodic cleanup of idle buckets
            if now - self._last_gc > self._window * 2:
                stale = [k for k, q in self._buckets.items() if not q or q[-1] < cutoff]
                for k in stale:
                    del self._buckets[k]
                self._last_gc = now

            bucket = self._buckets.get(key)
            if bucket is None:
                # Enforce bounded memory via LRU eviction when capacity is reached
                while len(self._buckets) >= self._max_buckets:
                    self._buckets.popitem(last=False)
                bucket = collections.deque()
                self._buckets[key] = bucket
            else:
                self._buckets.move_to_end(key)

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self._max_requests:
                retry_after = max(1, int(self._window - (now - bucket[0])) + 1)
                return False, retry_after

            bucket.append(now)
            return True, 0


def _ip_key(request: Request) -> str:
    # Never read X-Forwarded-For here: any caller can forge it. Behind a trusted proxy,
    # uvicorn already rewrites request.client (see its --forwarded-allow-ips).
    client = request.client
    return f"ip:{client.host if client else 'unknown'}"


def _extract_host_without_port(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        # IPv6 literal [::1]:8000
        end = host.find("]")
        return host[1:end] if end != -1 else host
    return host.split(":", 1)[0]


def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/").lower()


class SecurityMiddleware(BaseHTTPMiddleware):
    """Enforce Host/Origin allowlists, body limits, rate limits, Bearer auth, and headers."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        api_key: str,
        allowed_hosts: list[str],
        rate_limiter: SlidingWindowRateLimiter,
        allowed_origins: list[str] | None = None,
        max_body_bytes: int = _DEFAULT_MAX_BODY_BYTES,
    ) -> None:
        super().__init__(app)
        self._api_key = api_key.strip()
        self._allowed_hosts = {h.strip().lower() for h in allowed_hosts if h.strip()}
        self._allow_all_hosts = "*" in self._allowed_hosts
        self._allowed_origins = {
            _normalize_origin(o) for o in (allowed_origins or []) if o.strip()
        }
        self._allow_all_origins = "*" in self._allowed_origins
        self._limiter = rate_limiter
        self._max_body_bytes = max_body_bytes

    def _is_origin_allowed(self, origin_header: str) -> bool:
        if self._allow_all_origins:
            return True
        norm = _normalize_origin(origin_header)
        if not norm or norm == "null":
            return False
        if norm in self._allowed_origins:
            return True
        parsed = urlparse(norm)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        return self._allow_all_hosts or parsed.hostname.lower() in self._allowed_hosts

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # 1. Host header validation (fail-closed DNS rebinding protection)
        if not self._allow_all_hosts:
            req_host = _extract_host_without_port(request.headers.get("host", ""))
            if not self._allowed_hosts or req_host not in self._allowed_hosts:
                return _error_response("forbidden_host", "Invalid Host header.", 403)

        # 2. Origin header validation (protects local & CORS-restricted endpoints)
        origin_header = request.headers.get("origin")
        if origin_header is not None and not self._is_origin_allowed(origin_header):
            return _error_response("forbidden_origin", "Invalid Origin header.", 403)

        path = request.url.path
        auth_exempt = path in _AUTH_EXEMPT_PATHS or request.method == "OPTIONS"
        rate_exempt = path in _RATE_LIMIT_EXEMPT_PATHS

        # 3. Rate limiting (includes /readyz and OPTIONS; runs before auth rejection)
        is_valid_token = True
        token = ""
        if self._api_key and not auth_exempt:
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
            is_valid_token = bool(
                token and secrets.compare_digest(token.encode(), self._api_key.encode())
            )

        if not rate_exempt:
            # Key valid tokens by hash; invalid/missing tokens, /readyz, and OPTIONS share
            # the caller IP bucket so rotating random Bearer guesses cannot dodge throttling.
            if self._api_key and not auth_exempt and is_valid_token:
                digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
                rate_key = f"tok:{digest}"
            else:
                rate_key = _ip_key(request)

            allowed, retry_after = self._limiter.allow(rate_key)
            if not allowed:
                return _error_response(
                    "rate_limit_exceeded",
                    "Too many requests.",
                    429,
                    headers={"Retry-After": str(retry_after)},
                )

        # 4. Optional Bearer API key authentication
        if self._api_key and not auth_exempt and not is_valid_token:
            return _error_response(
                "unauthorized",
                "Valid Bearer API key required.",
                401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        # 5. Request body size limit (guards JSON-RPC parser against oversized payloads)
        if request.method in _BODY_METHODS:
            cl_header = request.headers.get("content-length")
            if cl_header is not None:
                try:
                    content_length = int(cl_header)
                except ValueError:
                    return _error_response("bad_request", "Invalid Content-Length header.", 400)
                if content_length < 0:
                    return _error_response("bad_request", "Invalid Content-Length header.", 400)
                if content_length > self._max_body_bytes:
                    return _error_response("payload_too_large", "Request body too large.", 413)
            else:
                chunks: list[bytes] = []
                total = 0
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > self._max_body_bytes:
                        return _error_response("payload_too_large", "Request body too large.", 413)
                    chunks.append(chunk)
                buffered = b"".join(chunks)
                sent = False

                async def _replay_receive() -> Message:
                    nonlocal sent
                    if not sent:
                        sent = True
                        return {"type": "http.request", "body": buffered, "more_body": False}
                    return {"type": "http.disconnect"}

                request = Request(request.scope, _replay_receive)

        response = await call_next(request)
        return _apply_security_headers(response)
