"""FastAPI entry point, transport compression, hashed static assets, and cleanup loops."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from app.metrics import EventLoopLagMonitor, format_server_timing, get_rss_bytes
from app.models import (
    CreateRoomResponse,
    PlayerEventMessage,
    RoomExistsResponse,
    WikiSearchResponse,
)
from app.rooms import MAX_PLAYERS_PER_ROOM, RoomManager
from app.wiki import WikiClient, WikiError, normalize_wiki_map_url
from app.ws_handlers import ConnectionHub, router as ws_router

CLEANUP_INTERVAL_SECONDS = 10.0
WIKI_CSS_REFRESH_SECONDS = 86400.0
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://en.wikipedia.org; "
    "img-src 'self' https://*.wikimedia.org https://*.wikipedia.org data:; "
    "font-src 'self' https://*.wikimedia.org https://*.wikipedia.org data:; "
    "connect-src 'self' ws: wss:; "
    "frame-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)
ROOM_CREATE_RATE_LIMIT = int(os.environ.get("ROOM_CREATE_RATE_LIMIT", "10"))
SEARCH_RATE_LIMIT = int(os.environ.get("SEARCH_RATE_LIMIT", "30"))
RATE_LIMIT_WINDOW_SECONDS = float(os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "60"))
WIKI_STYLESHEET_URL = (
    "https://en.wikipedia.org/w/load.php?lang=en&modules="
    "ext.phonos.styles%7Cext.phonos.icons%7Cext.cite.parsoid.styles%7C"
    "ext.cite.styles%7Cext.tmh.player.styles%7Cmediawiki.skinning.content.parsoid%7C"
    "mediawiki.skinning.interface%7Csite.styles&only=styles&skin=vector"
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_WS_RE = re.compile(r"\s+")
_CSS_PUNCT_RE = re.compile(r"\s*([{:;,}])\s*")


def _parse_ip(raw: str | None) -> str | None:
    """Parse and normalize an IPv4/IPv6 literal, returning None if invalid."""
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def get_client_ip(request: Request) -> str:
    """Resolve client IP from local tunnel, Render proxy, or direct socket peer."""
    peer_host = request.client.host if request.client and request.client.host else ""

    # Trust CF-Connecting-IP strictly when arriving from local tunnel loopback.
    if peer_host in ("127.0.0.1", "::1"):
        cf_ip = _parse_ip(request.headers.get("cf-connecting-ip"))
        if cf_ip is not None:
            return cf_ip
        return peer_host

    # When deployed on Render, trust the leftmost valid IP from X-Forwarded-For.
    if os.environ.get("RENDER", "").strip().lower() in ("1", "true", "yes"):
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            for part in xff.split(","):
                parsed = _parse_ip(part)
                if parsed is not None:
                    return parsed

    return _parse_ip(peer_host) or peer_host or "unknown"


class SlidingWindowRateLimiter:
    """Bounded-memory per-IP sliding-window HTTP rate limiter."""

    def __init__(
        self,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] | None = None,
        max_keys: int = 10_000,
    ) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._now = clock or time.monotonic
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()

    def allow(self, key: str) -> tuple[bool, int]:
        """Record a request if under limit; return (allowed, retry_after_seconds)."""
        if self.limit <= 0 or self.window_seconds <= 0:
            return True, 0
        now = self._now()
        cutoff = now - self.window_seconds
        bucket = self._buckets.get(key)
        if bucket is not None:
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                self._buckets.pop(key, None)
                bucket = None
            else:
                self._buckets.move_to_end(key)

        if bucket is not None and len(bucket) >= self.limit:
            retry_after = max(1, math.ceil(bucket[0] + self.window_seconds - now))
            return False, retry_after

        if bucket is None:
            while len(self._buckets) >= self._max_keys:
                self._buckets.popitem(last=False)
            bucket = deque()
            self._buckets[key] = bucket
        bucket.append(now)
        return True, 0


def _enforce_rate_limit(request: Request, limiter: SlidingWindowRateLimiter) -> None:
    """Raise HTTP 429 with Retry-After when the resolved client IP exceeds quota."""
    client_ip = get_client_ip(request)
    allowed, retry_after = limiter.allow(client_ip)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please slow down.",
            headers={"Retry-After": str(retry_after)},
        )


def minify_css(raw_css: str) -> str:
    """Lightweight dependency-free CSS minifier."""
    no_comments = _CSS_COMMENT_RE.sub("", raw_css)
    collapsed = _CSS_WS_RE.sub(" ", no_comments)
    tight = _CSS_PUNCT_RE.sub(r"\1", collapsed)
    return tight.replace(";}", "}").strip()


def minify_js(raw_js: str) -> str:
    """Safe dependency-free JS minifier preserving strings, regexes, and template literals."""
    lines: list[str] = []
    for line in raw_js.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _build_static_assets() -> tuple[str, dict[str, tuple[bytes, str]], dict[str, tuple[bytes, str]]]:
    """Read, minify, and content-hash static assets in memory at startup."""
    assets: dict[str, tuple[bytes, str]] = {}
    unhashed_virtual: dict[str, tuple[bytes, str]] = {}
    index_path = STATIC_DIR / "index.html"
    index_html = index_path.read_text(encoding="utf-8") if index_path.exists() else ""

    avatar_options_path = STATIC_DIR / "avatar_options.json"
    if avatar_options_path.exists():
        options_data = json.loads(avatar_options_path.read_text(encoding="utf-8"))
        options_js = f"window.WikiRaceAvatarOptions={json.dumps(options_data, separators=(',', ':'))};\n"
        options_bytes = options_js.encode("utf-8")
        options_hash = hashlib.sha256(options_bytes).hexdigest()[:10]
        options_rel = f"/static/avatar-options.{options_hash}.js"
        assets[options_rel] = (options_bytes, "application/javascript; charset=utf-8")
        unhashed_virtual["/static/avatar-options.js"] = (
            options_bytes,
            "application/javascript; charset=utf-8",
        )
        index_html = index_html.replace("/static/avatar-options.js", options_rel)

    css_path = STATIC_DIR / "style.css"
    if css_path.exists():
        css_bytes = minify_css(css_path.read_text(encoding="utf-8")).encode("utf-8")
        css_hash = hashlib.sha256(css_bytes).hexdigest()[:10]
        css_rel = f"/static/style.{css_hash}.css"
        assets[css_rel] = (css_bytes, "text/css; charset=utf-8")
        index_html = index_html.replace("/static/style.css", css_rel)

    for script_name in ("avatar.js", "app.js"):
        js_path = STATIC_DIR / script_name
        if js_path.exists():
            js_bytes = minify_js(js_path.read_text(encoding="utf-8")).encode("utf-8")
            js_hash = hashlib.sha256(js_bytes).hexdigest()[:10]
            stem = script_name[:-3]
            js_rel = f"/static/{stem}.{js_hash}.js"
            assets[js_rel] = (js_bytes, "application/javascript; charset=utf-8")
            index_html = index_html.replace(f"/static/{script_name}", js_rel)

    return index_html, assets, unhashed_virtual


async def _cleanup_loop(room_manager: RoomManager, hub: ConnectionHub) -> None:
    """Periodically time out expired races, evict stale disconnects, and delete old rooms."""
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        timed_out = await room_manager.timeout_expired_races()
        for room_code, game_over in timed_out:
            await hub.broadcast(room_code, game_over)
        notices = await room_manager.cleanup_expired()
        for notice in notices:
            await hub.broadcast(
                notice.room_code,
                PlayerEventMessage(
                    type="player_left",
                    username=notice.username,
                    host=notice.host,
                    players=notice.players,
                    permanent=True,
                    reason="timeout",
                ),
            )


async def _wiki_stylesheet_loop(app: FastAPI, wiki: WikiClient) -> None:
    """Fetch Wikipedia's article stylesheet bundle on startup and refresh daily."""
    while True:
        raw_css = await wiki.fetch_stylesheet_bundle(WIKI_STYLESHEET_URL)
        if raw_css:
            css_hash = hashlib.sha256(raw_css).hexdigest()[:10]
            app.state.wiki_stylesheet = {
                "url": f"/static/wiki-styles.{css_hash}.css",
                "bytes": raw_css,
            }
        await asyncio.sleep(WIKI_CSS_REFRESH_SECONDS)


def create_app(
    room_manager: RoomManager | None = None,
    wiki_client: WikiClient | None = None,
    rate_limit_clock: Callable[[], float] | None = None,
) -> FastAPI:
    """Build and configure the FastAPI application instance."""
    index_html, hashed_assets, virtual_assets = _build_static_assets()
    room_create_limiter = SlidingWindowRateLimiter(
        limit=ROOM_CREATE_RATE_LIMIT,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
        clock=rate_limit_clock,
    )
    search_limiter = SlidingWindowRateLimiter(
        limit=SEARCH_RATE_LIMIT,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
        clock=rate_limit_clock,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        rm = room_manager or RoomManager()
        wiki = wiki_client or WikiClient()
        hub = ConnectionHub()
        lag_monitor = EventLoopLagMonitor()
        bg_tasks: set[asyncio.Task] = set()

        app.state.room_manager = rm
        app.state.wiki_client = wiki
        app.state.connection_hub = hub
        app.state.lag_monitor = lag_monitor
        app.state.last_move_timings = deque(maxlen=200)
        app.state.background_tasks = bg_tasks
        app.state.wiki_stylesheet = None

        cleanup_task = asyncio.create_task(_cleanup_loop(rm, hub))
        lag_task = asyncio.create_task(lag_monitor.run())
        css_task = (
            asyncio.create_task(_wiki_stylesheet_loop(app, wiki))
            if wiki_client is None
            else None
        )
        try:
            yield
        finally:
            cleanup_task.cancel()
            lag_task.cancel()
            if css_task is not None:
                css_task.cancel()
            rm.cancel_all_tasks()
            for task in list(bg_tasks):
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cleanup_task
            with contextlib.suppress(asyncio.CancelledError):
                await lag_task
            if css_task is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await css_task
            for task in list(bg_tasks):
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if wiki_client is None:
                await wiki.close()

    app = FastAPI(title="WikiRace", version="1.0.0", lifespan=lifespan)
    app.state.room_create_limiter = room_create_limiter
    app.state.search_limiter = search_limiter
    app.add_middleware(GZipMiddleware, minimum_size=500)

    @app.middleware("http")
    async def server_timing_middleware(request: Request, call_next):
        request.state.server_timings = {}
        t0 = time.perf_counter()
        response = await call_next(request)
        total_ms = (time.perf_counter() - t0) * 1000.0
        timings = {"total": total_ms}
        timings.update(getattr(request.state, "server_timings", {}))
        response.headers["Server-Timing"] = format_server_timing(timings)
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        return response

    app.include_router(ws_router)

    @app.get("/static/{asset_name}")
    async def serve_hashed_or_static(asset_name: str, request: Request) -> Response:
        """Serve content-hashed minified assets and self-hosted Wikipedia CSS."""
        rel_path = f"/static/{asset_name}"
        if rel_path in hashed_assets:
            content, media_type = hashed_assets[rel_path]
            return Response(
                content=content,
                media_type=media_type,
                headers={"Cache-Control": "public, max-age=31536000, immutable"},
            )
        if rel_path in virtual_assets:
            content, media_type = virtual_assets[rel_path]
            return Response(
                content=content,
                media_type=media_type,
                headers={"Cache-Control": "no-cache"},
            )
        wiki_css = getattr(request.app.state, "wiki_stylesheet", None)
        if isinstance(wiki_css, dict) and wiki_css.get("url") == rel_path:
            return Response(
                content=wiki_css["bytes"],
                media_type="text/css; charset=utf-8",
                headers={"Cache-Control": "public, max-age=31536000, immutable"},
            )
        disk_path = (STATIC_DIR / asset_name).resolve()
        if disk_path.parent != STATIC_DIR.resolve() or not disk_path.is_file():
            raise HTTPException(status_code=404, detail="Static file not found.")
        return FileResponse(disk_path)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> HTMLResponse:
        """Serve the single-page frontend with content-hashed asset links."""
        return HTMLResponse(
            content=index_html,
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Lightweight Render health-check endpoint (no Wikipedia calls)."""
        return {"status": "ok"}

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        """Avoid spurious 404 console errors when browsers request /favicon.ico."""
        return Response(status_code=204)

    @app.get("/debug/stats")
    async def debug_stats(
        request: Request,
        token: str = Query(default=""),
    ) -> dict:
        """Protected diagnostics endpoint exposing cache, memory, and loop-lag metrics."""
        expected = os.environ.get("DEBUG_STATS_TOKEN", "")
        if not expected:
            raise HTTPException(status_code=404, detail="Not found.")
        auth_header = request.headers.get("authorization", "")
        bearer = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        provided = bearer or token
        if not provided or not hmac.compare_digest(provided, expected):
            raise HTTPException(status_code=403, detail="Forbidden.")

        wiki: WikiClient = request.app.state.wiki_client
        rm: RoomManager = request.app.state.room_manager
        lag: EventLoopLagMonitor = request.app.state.lag_monitor
        rss = get_rss_bytes()
        timings = list(getattr(request.app.state, "last_move_timings", ()))
        recent = [
            {
                "cache_hit": t.cache_hit,
                "total_ms": round(t.total_ms, 2),
                "wiki_fetch_ms": round(t.wiki_fetch_ms, 2),
                "parse_sanitize_ms": round(t.parse_sanitize_ms, 2),
                "link_extract_ms": round(t.link_extract_ms, 2),
                "toc_extract_ms": round(t.toc_extract_ms, 2),
                "json_serialize_ms": round(t.json_serialize_ms, 2),
                "ws_send_ms": round(t.ws_send_ms, 2),
            }
            for t in timings[-100:]
        ]
        wiki_css = getattr(request.app.state, "wiki_stylesheet", None)
        return {
            **wiki.stats(),
            "self_hosted_wiki_css": bool(wiki_css),
            "rooms_count": len(rm.rooms),
            "event_loop_lag_ms": round(lag.current_lag_ms, 2),
            "event_loop_lag_p95_ms": round(lag.p95_lag_ms(), 2),
            "event_loop_lag_max_ms": round(lag.max_lag_ms, 2),
            "rss_bytes": rss,
            "rss_mb": round(rss / (1024 * 1024), 2),
            "recent_moves": recent,
        }

    @app.post("/api/rooms", response_model=CreateRoomResponse, status_code=201)
    async def create_room(request: Request) -> CreateRoomResponse:
        """Allocate a new 6-character room code."""
        _enforce_rate_limit(request, request.app.state.room_create_limiter)
        rm: RoomManager = request.app.state.room_manager
        room = rm.create_room()
        return CreateRoomResponse(code=room.code)

    @app.get("/api/rooms/{room_code}", response_model=RoomExistsResponse)
    async def get_room_status(room_code: str, request: Request) -> RoomExistsResponse:
        """Check whether a room exists and its current capacity."""
        rm: RoomManager = request.app.state.room_manager
        room = rm.get_room(room_code)
        if room is None:
            raise HTTPException(status_code=404, detail="Room not found.")
        return RoomExistsResponse(
            code=room.code,
            state=room.state,
            player_count=len(rm.active_players(room)),
            max_players=MAX_PLAYERS_PER_ROOM,
        )

    @app.get("/api/wiki/search", response_model=WikiSearchResponse)
    async def search_wiki(
        request: Request,
        q: str = Query(default="", min_length=0, max_length=120),
    ) -> WikiSearchResponse:
        """Proxy Wikipedia opensearch suggestions for manual article picking."""
        _enforce_rate_limit(request, request.app.state.search_limiter)
        wiki: WikiClient = request.app.state.wiki_client
        cleaned = q.strip()
        if not cleaned:
            return WikiSearchResponse(query=cleaned, results=[])
        try:
            t_wiki = time.perf_counter()
            results = await wiki.search_articles(cleaned)
            request.state.server_timings["wiki_search"] = (time.perf_counter() - t_wiki) * 1000.0
        except WikiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return WikiSearchResponse(query=cleaned, results=results)

    @app.get("/api/wiki/map")
    async def proxy_wiki_map(
        request: Request,
        url: str = Query(..., min_length=1, max_length=2048),
    ) -> Response:
        """Proxy Wikimedia Kartographer static map images with Wikipedia Referer."""
        normalized_url = normalize_wiki_map_url(url)
        if normalized_url is None:
            raise HTTPException(status_code=400, detail="Invalid Wikimedia map URL.")
        wiki: WikiClient = request.app.state.wiki_client
        try:
            content, media_type = await wiki.fetch_map_image(normalized_url)
        except WikiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Cache-Control": "public, max-age=86400",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return app


app = create_app()
