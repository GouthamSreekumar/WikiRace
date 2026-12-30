# WikiRace — Technical Documentation

WikiRace is a real-time multiplayer Wikipedia speedrun web application. Up to 8 players join a room via a 6-character code, start on the same Wikipedia article, and race by clicking main-namespace Wikipedia links until the first player reaches the target article.

---

## 1. Tech Stack

- **Backend**: Python 3.11+, FastAPI (`>=0.115.0`), Uvicorn (`>=0.32.0`) with native WebSockets (`--ws websockets --ws-per-message-deflate true`), Pydantic v2 (`>=2.9.0`), `httpx[http2]` (`>=0.27.0`), `lxml` (`>=5.0.0`), `tinycss2` (`>=1.3.0`).
- **Frontend**: Vanilla HTML/CSS/JavaScript ([static/index.html](static/index.html), [static/style.css](static/style.css), [static/app.js](static/app.js), [static/avatar.js](static/avatar.js)) — no frontend build step or framework dependencies. Assets and [static/avatar_options.json](static/avatar_options.json) (exposed as `/static/avatar-options.js`) are minified and SHA-256 content-hashed in memory by `app/main.py` at server startup.
- **External Data Source**: English Wikipedia REST HTML (`https://en.wikipedia.org/api/rest_v1/page/html/{slug}`), REST Summary (`https://en.wikipedia.org/api/rest_v1/page/summary/{slug}`), Action API (`https://en.wikipedia.org/w/api.php` for `opensearch`, page metadata/disambiguation checks, incoming backlinks, and random pages), and Wikipedia Vector article CSS bundles.
- **Testing**: `pytest` (`>=8.0.0`), `anyio`, FastAPI `TestClient`, headless Chrome/Edge CDP browser test (`tests/test_dom.py`), and load/payload benchmark (`scripts/load_test.py`).

---

## 2. Project Structure

```text
WikiRace/
├── app/
│   ├── __init__.py
│   ├── main.py            # FastAPI app factory, gzip, static asset hashing, HTTP routes, background loops
│   ├── metrics.py         # ArticleTiming, MoveTiming, EventLoopLagMonitor, RSS & Server-Timing helpers
│   ├── models.py          # RoomState/ErrorCode enums, Room/Player dataclasses, Pydantic WS/HTTP schemas
│   ├── rooms.py           # RoomManager: room lifecycle, locks, move validation, prefetch auth, tab rule
│   ├── wiki.py            # WikiClient, lxml allowlist sanitizer, zlib ByteTTLLRUCache, PrioritySemaphore
│   └── ws_handlers.py     # ConnectionHub, 25s heartbeat loop, WebSocket endpoint & message dispatcher
├── static/
│   ├── index.html         # Single-page UI (Landing, Lobby, Countdown, Game, Results, Modals)
│   ├── style.css          # Theme, layout, lobby/race/results styling, overlays, tags, avatar editor
│   ├── app.js             # WebSocket client, sandboxed iframe renderer, TOC, collapsibles, tab rule, avatar UI
│   ├── avatar_options.json# Shared allow-list & defaults for face avatar parts and colours
│   ├── avatar.js          # Inline SVG face avatar renderer (0 0 100 100 viewBox) & normalizer
│   ├── avatar-test.html   # Standalone 32 px / 128 px avatar combination test harness
│   └── avatar-test.js     # Grid renderer for static/avatar-test.html
├── tests/
│   ├── conftest.py        # FakeClock and MockWikiClient test doubles
│   ├── test_dom.py        # Headless Chrome/Edge CDP tests for collapsibles, TOC, iframe height, avatars
│   ├── test_rooms.py      # RoomManager unit tests (moves, concurrency, lifecycle, leave, prefetch, tab rule, avatars)
│   ├── test_wiki.py       # Normalization, namespace filtering, sanitization, cache eviction, summaries
│   └── test_ws.py         # HTTP + WebSocket end-to-end integration tests
├── scripts/
│   └── load_test.py       # Multi-player race benchmark & payload size profiler
├── README.md              # Quick-start and performance benchmark summary
├── document.md            # Full technical documentation
├── requirements.txt       # Python dependencies
├── render.yaml            # Render deployment blueprint (single-worker free tier)
├── cloudflared.yml        # Cloudflare Tunnel ingress config (wikirace.gouthamsreekumar.dev -> 127.0.0.1:8005)
├── start.bat              # Windows background launcher (uvicorn on :8005 + cloudflared tunnel)
├── stop.bat               # Windows background stopper for server and tunnel
└── start_wikirace.ps1     # Foreground PowerShell runner for uvicorn + cloudflared
```

---

## 3. Architecture & Room State Machine

All room state lives in memory inside a single `RoomManager` instance (`app/rooms.py`), protected per room by an `asyncio.Lock` (`Room.lock`). **Single-worker execution (`--workers 1`) is required** because rooms and live WebSocket connections (`ConnectionHub`) are stored in process memory.

```mermaid
stateDiagram-v2
    [*] --> LOBBY: "POST /api/rooms + WS join"
    LOBBY --> COUNTDOWN: "start_game (host, start != end)"
    COUNTDOWN --> RUNNING: "start_at reached (3.0s)"
    COUNTDOWN --> FINISHED: "all connected players quit/disconnect (ABANDONED)"
    RUNNING --> FINISHED: "first move reaches target (WINNER)"
    RUNNING --> FINISHED: "0 connected non-disqualified players left (ABANDONED)"
    RUNNING --> FINISHED: "RACE_TIME_LIMIT_SECONDS elapsed (TIMEOUT, no winner)"
    FINISHED --> LOBBY: "play_again (host)"
```

### Room Lifecycle Rules (`app/rooms.py`)

- **Room Codes**: 6 characters drawn from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (ambiguous characters `0/O/1/I` excluded).
- **Capacity & Usernames**:
  - `MAX_PLAYERS_PER_ROOM = 8` (counting active players who have not `quit` or been `permanently_removed`).
  - Usernames are trimmed, `1..24` characters (`MAX_USERNAME_LENGTH`), with control characters rejected.
  - Joining mid-race in `COUNTDOWN`, `RUNNING`, or `FINISHED` is rejected for new players (`game_in_progress`), while existing players who have not `quit` can reconnect seamlessly.
- **Disconnects, Reconnects, and Expiry**:
  - On first join, the server generates a `secrets.token_urlsafe(32)` `reconnect_token` stored on `Player` and sent only to that client in its initial `room_state` payload (`include_reconnect_token=True`). The frontend stores it in `sessionStorage` keyed by room code and username (`wikirace_reconnect_token:<ROOM>:<USERNAME>`), and clears it on explicit leave or fatal auth/room errors.
  - On socket drop, `disconnect_player` sets `connected = False` and records `disconnected_at` (unless already `quit` or `permanently_removed`).
  - Reclaiming an existing disconnected username within the grace window requires `{"type": "auth", "token": "..."}` as the **first WebSocket message** (never in the URL query string). Sockets connecting for an existing username that fail to send `auth` within `RECONNECT_AUTH_TIMEOUT_SECONDS` (`5.0s`), send another message first, or fail constant-time `hmac.compare_digest` verification receive `auth_required` / `invalid_token` and are closed (`4001`).
  - If the host leaves or disconnects, host ownership transfers to the first remaining connected active player (or first active player if none are connected).
  - A background cleanup loop (`CLEANUP_INTERVAL_SECONDS = 10.0` in `app/main.py`) runs `timeout_expired_races()` and `cleanup_expired()`:
    - Active races also schedule a per-room `timeout_task` (`_run_race_timeout`) for `RACE_TIME_LIMIT_SECONDS` (default `600` seconds / 10 minutes), ending the race with `FinishReason.TIMEOUT` and `winner=None`. Late moves past the deadline are rejected with `wrong_state`, and the UI shows a live `#race-countdown` (`Time Left`) in the race header (highlighted urgent in the final 60s).
    - Disconnected players past `RECONNECT_GRACE_SECONDS = 60.0` are marked `permanently_removed = True` and broadcast as `player_left(permanent=True, reason="timeout")`.
    - Empty rooms older than `EMPTY_ROOM_TTL_SECONDS = 600.0` (10 min) are deleted.
    - Finished rooms older than `FINISHED_ROOM_TTL_SECONDS = 1800.0` (30 min) with no connected players are deleted.
- **Explicit Leave (`leave_room`)**:
  - In `LOBBY`, leaving removes the player cleanly.
  - In `COUNTDOWN` / `RUNNING`, leaving marks `player.quit = True`, locks them out from rejoining that round, and abandons the race (`FinishReason.ABANDONED`) if no connected players remain.
  - In `FINISHED`, leaving removes the player from the room.

---

## 4. Core Features

### 4.1 Article Selection & Validation (`app/wiki.py`, `app/rooms.py`)
- **Manual Mode**: Client queries `GET /api/wiki/search?q=...` (280 ms debounce) backed by Wikipedia's `opensearch` namespace-0 API. Selecting a title validates it via `resolve_title` (resolves redirects, rejects missing pages and disambiguation pages). Target articles (`slot="end"`) also require at least `MIN_END_INCOMING_LINKS = 5` incoming main-namespace backlinks.
- **Random Mode**: `get_random_article` tries up to `MAX_RANDOM_ATTEMPTS = 5` times, rejecting list/index/outline/timeline pages (`LIST_TITLE_PREFIXES`), redirects, disambiguation pages, pages with fewer than `MIN_RANDOM_OUTGOING_LINKS = 15` sanitized outgoing links, and (for targets) `< 5` incoming backlinks.
- **Background Start Prefetch**: Selecting/rerolling the `start` article in the lobby triggers a low-priority background prefetch (`_prefetch_lobby_start`) so race start is instant.

### 4.2 Target Article Summary (`TargetSummary`)
When the target article (`slot="end"`) is chosen or re-rolled, `RoomManager.update_config` fetches `WikiClient.get_article_summary` from Wikipedia's REST summary endpoint (`/api/rest_v1/page/summary/{slug}`):
- Populates `description`, `extract`, and `thumbnail_url` on `ArticleSummary`.
- Displayed in `#lobby-target-summary` while waiting in the lobby, and accessible during a race via the `?` button (`#btn-target-info`) next to the target title, opening `#target-info-overlay`.

### 4.3 Authoritative Anti-Cheat & Sanitization (`app/wiki.py`)
- **Strict Link Verification & Back Move**: For forward clicks (`{"type": "move", "title": "..."}`), the server checks `room.state == RUNNING`, ensures the player is active, not `quit`, not `disqualified`, and not `finished`, verifies the target does not use any prefix in `NON_MAIN_NAMESPACES` (`File`, `Category`, `Special`, `Help`, `Wikipedia`, `Template`, `Portal`, `Talk`, etc.), and confirms the normalized title exists in `current_links` — the `frozenset[str]` extracted exclusively from surviving `a[data-wiki-title]` elements produced by `sanitize_article_document`. Each player maintains a separate `nav_stack` (`list[str]`) alongside chronological `path` history: sending `{"type": "back"}` (via `#btn-back-article`) pops `nav_stack`, restores the previous article and its outgoing link set, increments `clicks` by `1`, and appends the revisited article to `path` so end-of-race results preserve the full route.
- **Single-Winner Concurrency Guarantee**: `process_move` and `process_back` validate state under `room.lock`, perform network/HTML work outside the lock, and re-acquire `room.lock` to verify `room.state == RUNNING` and active-page/stack consistency before committing atomically. Simultaneous winning moves yield exactly one winner.
- **HTML & CSS Sanitization (`lxml` + `tinycss2`)**:
  - Drops dangerous tags (`DECOMPOSE_TAGS`: `script`, `iframe`, `form`, `svg`, `audio`, `video`, etc.) and edit markers (`mw-editsection`, `mw-empty-elt`).
  - Unwraps unknown tags while keeping text; filters attributes against `GLOBAL_ALLOWED_ATTRS` and `TAG_ALLOWED_ATTRS`.
  - Parses `<style>` blocks (`tinycss2.parse_stylesheet`) and inline `style` attributes (`tinycss2.parse_declaration_list`), blocking `@import`, `url(...)` (including CSS-escaped forms like `\75rl(...)`), `expression(...)`, `behavior`, `-moz-binding`, `javascript:`/`vbscript:`, and parse errors while preserving safe Wikipedia table, navbox, `@media`/`@supports`, and Parsoid TemplateStyles rules.
  - Rewrites valid Wikipedia article links to `href="#w"` + `data-wiki-title="..."`, preserves same-page `#anchor` links, disables external/redlink anchors, upgrades image URLs (`src`/`srcset`) to HTTPS, and marks infobox/lead images `loading="eager"` with remaining images `loading="lazy"`.
- **Content Security Policy & Zero-Trust Sandbox Rendering (`app/main.py`, `static/app.js`)**:
  - Every HTTP response carries a strict `Content-Security-Policy` header (`default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline' https://en.wikipedia.org; img-src 'self' https://*.wikimedia.org https://*.wikipedia.org data:; font-src 'self' https://*.wikimedia.org https://*.wikipedia.org data:; connect-src 'self' ws: wss:; frame-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'`).
  - Articles render inside `<iframe id="article-frame" sandbox="allow-same-origin" scrolling="no">` (scripts blocked). Across moves, `#article-frame` swaps `#mw-article-root` and TemplateStyles inside the existing `contentDocument` in place when stylesheets match.
  - Supports `[hide]`/`[show]` collapsible tables/divs (including `autocollapse` and nested subgroups), auto-generated desktop sticky TOC + mobile TOC drawer (`h2`/`h3` outside infoboxes/navboxes/tables), and back-button navigation trapping (`pushRaceHistoryGuard`).

### 4.4 Hover / Touch Prefetching
- Hovering a `.wiki-link` for `120 ms` (or `pointerdown` for `touch`/`pen`) emits `{"type": "prefetch", "title": "..."}`.
- `RoomManager.authorize_prefetch` enforces: `RUNNING` state, active connected non-disqualified player, valid main-namespace link on the player's current page, `<= 3` in-flight prefetches per player, and `<= 10/sec` per room.
- Disallowed or rate-limited prefetches are dropped silently; prefetches run at `priority=False` and never increment `clicks` or emit WebSocket messages.

### 4.5 Tab-Switch Disqualification Rule
- **Host Configuration**: In `LOBBY`, the host can toggle `#toggle-tab-disqualify` ("No tab switching"), sending `{"type": "set_tab_rule", "enabled": bool}`. Non-hosts see the setting read-only in `#ro-tab-rule`; during a race, `#race-tab-rule-pill` displays when active.
- **Detection & Enforcement**:
  - When enabled during `RUNNING`, `static/app.js` listens to `document` `visibilitychange` (chosen over `window.blur` so clicking inside the same-page `#article-frame` iframe does not trigger a false positive) and reports `{"type": "tab_hidden"}` and `{"type": "tab_visible"}`.
  - Server-side, `mark_tab_hidden` records `player.tab_hidden_at` and starts a `TAB_SWITCH_GRACE_SECONDS` (`3.0s`) grace timer (`player.tab_dq_task`). Returning within 3 seconds (`tab_visible` -> `mark_tab_visible`) cancels the timer cleanly; disconnecting while hidden does **not** cancel that timer.
  - After 3 seconds hidden, `disqualify_player` marks `player.disqualified = True`, broadcasts `player_disqualified` (the client then locks `#article-frame` and reveals `#disqualified-overlay` + `#disqualified-banner`), blocks further `move`/`back`/`prefetch` requests, and transitions the room to `FINISHED` (`FinishReason.ABANDONED`) if zero connected non-disqualified players remain.
  - `start_race` and `play_again` reset `player.disqualified = False` and `player.tab_hidden_at = None` for new rounds.

### 4.6 Customizable Face Avatars (`static/avatar_options.json`, `static/avatar.js`, `app/models.py`, `app/rooms.py`)
- **Shared Option Schema & SVG Renderer**:
  - [static/avatar_options.json](static/avatar_options.json) is the single source of truth shared by the frontend renderer/editor (served as `/static/avatar-options.<hash>.js`) and the backend Pydantic allow-list (`AvatarConfig`).
  - Covers 17 fields: `head` (10 shapes), `eyes` (20 styles), `eyebrows` (13 styles + `"none"`), `nose` (6 styles + `"none"`), `mouth` (24 expressions), `hair` (29 styles + `"none"`/`bald`), `hair_color` (20 solids & two-tone gradients), `eye_color` (10 colours), `facial_hair` (11 styles + `"none"`), `face_details` (9 details + `"none"` incl. blush, scars, and face paint), `eyewear` (14 styles + `"none"`), `headwear` (20 styles + `"none"`), `earrings` (6 styles + `"none"`), `line_style` (`clean`, `marker`, `sketchy`, `dotted`), `outline_color` (`auto`, `inverted`, and 8 coloured inks), `face_color` (20 natural & fun skin tones), and `bg_color` (24 solid/gradient backdrops, `"transparent"`, and 5 doodle backgrounds: `doodle_grid`, `doodle_paper`, `doodle_stars`, `doodle_sparkles`, `doodle_speed`).
  - [static/avatar.js](static/avatar.js) composes inline `<svg viewBox="0 0 100 100">` portraits via `document.createElementNS` (no inline styles or external images, preserving strict CSP) following declarative `LAYER_RULES` (`backdrop -> back_hair -> ears_and_head -> blush -> lower_facial_hair -> nose -> eyes -> eyebrows -> face_details -> mouth -> mustache -> front_hair -> eyewear -> earrings -> headwear -> frame_border`). `HEADWEAR_RULES` governs hair compatibility (`full_cover` caps/hats/helmets suppress front hair & crown buns while clipping back hair below `clipBackY`; `hijab_cover` wraps the head perimeter and hides exterior hair; `band_over` renders headbands/ears/halos/crowns over front hair). `normalizeAvatar` and server `AvatarConfig` migrate legacy `accessory` payloads cleanly, strip unknown keys, and fall back missing/unknown IDs to `DEFAULTS`.
- **UI, Persistence & Reconnect**:
  - Landing displays a circular preview, shuffle button, and accessible keyboard/mobile editor modal (`#avatar-editor-overlay`) next to `#input-username` featuring scrollable category tabs, scrollable option grids, **Randomize**, **Undo**, and **Reset**. Selections persist in `localStorage` (`wikirace_avatar`, inside `try/catch` with random fallback on missing/corrupt data).
  - On initial WebSocket open, the client sends `{"type": "set_avatar", "avatar": ...}` as the first message (never in the URL). Reconnecting clients send `auth` instead and restore their server-stored avatar from `room_state`.
  - Avatars stay editable in `LOBBY`, lock once countdown begins (`COUNTDOWN` / `RUNNING` / `FINISHED`) until `play_again`, and render beside player names in the lobby (`28 px`), live race progress bar (`24 px`), and results cards (`32 px`).
- **Server Validation & Security**:
  - `AvatarConfig` enforces `extra="forbid"` and strict allow-list validation per option ID; no SVG or markup strings are accepted or stored.
  - `RoomManager.set_avatar` allows updates only for the sending player while `room.state == RoomState.LOBBY`, and enforces a sliding-window per-player rate limit (`AVATAR_RATE_LIMIT_MAX = 10` per `10.0s`, returning `ErrorCode.RATE_LIMITED`).

---

## 5. HTTP & WebSocket API

### HTTP Endpoints (`app/main.py`)

| Method & Path | Response / Purpose |
|---|---|
| `GET /` | Serves `index.html` (`Cache-Control: no-cache`) referencing content-hashed `/static/style.<hash>.css`, `/static/avatar-options.<hash>.js`, `/static/avatar.<hash>.js`, and `/static/app.<hash>.js`. |
| `GET /health` | Returns `{"status": "ok"}` (no Wikipedia dependency). |
| `GET /favicon.ico` | Returns `204 No Content`. |
| `POST /api/rooms` | `201 Created` -> `{"code": "<6-char>"}` (per-IP rate limit: `ROOM_CREATE_RATE_LIMIT`, HTTP `429` with `Retry-After` on overflow). |
| `GET /api/rooms/{room_code}` | `200` -> `RoomExistsResponse` (`code`, `state`, `player_count`, `max_players`), or `404`. |
| `GET /api/wiki/search?q=...` | `200` -> `WikiSearchResponse` (`query`, `results`), `429` if rate-limited (`SEARCH_RATE_LIMIT`), or `502` on upstream failure. |
| `GET /static/{asset_name}` | Serves immutable hashed JS/CSS bundles, daily self-hosted Wikipedia stylesheet (`/static/wiki-styles.<hash>.css`), or static files. |
| `GET /debug/stats` | Requires `DEBUG_STATS_TOKEN` (via `Authorization: Bearer <token>` or `?token=...`; returns `404` if unset, `403` if invalid). Exposes cache stats, loop lag, RSS memory, and recent move timings. |

### WebSocket Endpoint (`app/ws_handlers.py`, `app/models.py`)

Connect at: `ws(s)://<host>/ws/{room_code}?username={username}`

#### Client -> Server (`ClientMessage`)
- `{"type": "auth", "token": "..."}` — Reconnect authentication message (required as the first WebSocket message within `RECONNECT_AUTH_TIMEOUT_SECONDS = 5.0` when reclaiming an existing disconnected username).
- `{"type": "pong"}` — Heartbeat reply (server pings every `25.0s`).
- `{"type": "update_config", "slot": "start" | "end", "mode": "manual" | "random", "title": "..."}` — Host lobby config change.
- `{"type": "reroll_article", "slot": "start" | "end"}` — Host random re-roll.
- `{"type": "set_tab_rule", "enabled": bool}` — Host toggle for tab-switch disqualification (`LOBBY` only).
- `{"type": "set_avatar", "avatar": AvatarConfig}` — Set the caller's own validated face avatar (`LOBBY` only; rate-limited).
- `{"type": "start_game"}` — Host initiates `3.0s` countdown.
- `{"type": "move", "title": "..."}` — Validated link click (`min_length=1, max_length=300`).
- `{"type": "back"}` — Step back one page on the player's `nav_stack` (restores previous page's valid links, counts `+1` click, preserves full route in `path`).
- `{"type": "prefetch", "title": "..."}` — Silent hover/touch warm-cache hint.
- `{"type": "tab_hidden"}` / `{"type": "tab_switched"}` — Client notification on `visibilitychange` (`hidden`) while tab rule is enabled; starts the 3-second disqualification grace timer.
- `{"type": "tab_visible"}` — Client notification on `visibilitychange` (`visible`); cancels pending disqualification if within `TAB_SWITCH_GRACE_SECONDS`.
- `{"type": "leave_room"}` — Permanently leave room and close socket (`1000`).
- `{"type": "play_again"}` — Host resets `FINISHED` room to `LOBBY` (dropping `quit` and `permanently_removed` players).

#### Server -> Client
- `ping`: `{"type": "ping"}`
- `room_state`: Snapshot sent on join/reconnect/play_again (`code`, `state`, `host`, `you`, `reconnect_token` on initial join only, `start`, `end`, `disqualify_on_tab_switch`, `started_at`, `countdown_start_at`, `server_now`, `time_limit_seconds`, `players`, `your_path`, `can_go_back`, `current_article`, `results`). Hides `your_path` (`[]`) and `current_article` (`None`) during `LOBBY` and `COUNTDOWN`.
- `config_updated`: `{"type": "config_updated", "start": ..., "end": ..., "disqualify_on_tab_switch": bool}`
- `avatar_updated`: `{"type": "avatar_updated", "username": str, "avatar": AvatarConfig, "players": [...]}`
- `player_joined` / `player_reconnected` / `player_left`: Includes `username`, `host`, `players` (each with `avatar`), `permanent`, and optional `reason` (`"quit"` | `"timeout"`).
- `countdown_started`: `{"type": "countdown_started", "start_at": float, "server_now": float}`
- `game_started`: Includes `started_at`, `start_title`, `end_title`, `end_summary`, `disqualify_on_tab_switch`, `time_limit_seconds`, `article`, `your_path`, `players`.
- `player_disqualified`: `{"type": "player_disqualified", "username": str, "players": [...]}`
- `move_accepted`: Sent only to the moving player (`step`, `clicks`, `can_go_back`, `article`) for both `move` and `back`.
- `player_progress`: Broadcast to room (`username`, `clicks`, `players`) without leaking path/current article.
- `game_over`: `{"type": "game_over", "reason": "winner" | "abandoned" | "timeout", "winner": str | null, "elapsed_ms": int | null, "end_title": str | null, "results": [...]}` (each result includes `avatar`).
- `error`: `{"type": "error", "code": ErrorCode, "message": str}`. `ErrorCode` values: `room_not_found`, `room_full`, `duplicate_username`, `invalid_username`, `game_in_progress`, `not_host`, `wrong_state`, `invalid_config`, `invalid_namespace`, `invalid_move`, `wiki_error`, `invalid_message`, `auth_required`, `invalid_token`, `rate_limited`.

---

## 6. Performance, Caching & Telemetry

- **Byte-Capped Compressed Article Cache (`ByteTTLLRUCache`)**: Stores `zlib`-compressed sanitized HTML (`level=6`), precomputed `links`, and `stylesheets` up to `ARTICLE_CACHE_MAX_BYTES` (default `150 MB`) and `ARTICLE_CACHE_TTL_SECONDS` (default `6 hours`). Link verification (`get_article_links`) and prefetches read metadata without decompressing HTML.
- **Metadata Caches (`TTLLRUCache`)**: Separate 1,000-entry TTL/LRU caches for redirect resolution, incoming backlink counts, and REST `TargetSummary` metadata.
- **Single-Flight Deduplication & Priority Pooling**: Concurrent fetches for the same article share a single `asyncio.Future` (`_in_flight`), while `PrioritySemaphore` (`DEFAULT_WIKI_CONCURRENCY = 6`) gives `priority=True` real clicks precedence over `priority=False` prefetches. CPU-heavy `lxml` parsing/sanitization runs off the event loop via `asyncio.to_thread`.
- **Self-Hosted Wikipedia CSS**: `_wiki_stylesheet_loop` fetches Wikipedia's Vector stylesheet bundle on startup and refreshes every 24h (`WIKI_CSS_REFRESH_SECONDS = 86400.0`), serving it locally under immutable caching headers.
- **Transport Compression, Rate Limiting & Instrumentation**: `GZipMiddleware(minimum_size=500)` on HTTP, WebSocket `permessage-deflate`, `SlidingWindowRateLimiter` on `POST /api/rooms` and `GET /api/wiki/search` (trusting `CF-Connecting-IP` strictly when the TCP peer is loopback `127.0.0.1` / `::1` for the local `cloudflared` tunnel, and trusting `X-Forwarded-For` when `RENDER` is truthy), `Server-Timing` HTTP response headers, and `EventLoopLagMonitor` (sampling every 50 ms) exposed via `/debug/stats`.

---

## 7. Configuration & Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `RACE_TIME_LIMIT_SECONDS` | `600` (10 minutes) | Maximum duration of a running race before ending with `FinishReason.TIMEOUT`. |
| `TAB_SWITCH_GRACE_SECONDS` | `3.0` | Grace window in seconds before a hidden tab causes disqualification. |
| `WIKI_CONTACT` | `contact@wikirace.local` | Contact address embedded in `WikiClient`'s `User-Agent` header when unset on the injected `httpx` client. |
| `ROOM_CREATE_RATE_LIMIT` | `10` | Maximum `POST /api/rooms` requests per IP within `RATE_LIMIT_WINDOW_SECONDS`. |
| `SEARCH_RATE_LIMIT` | `30` | Maximum `GET /api/wiki/search` requests per IP within `RATE_LIMIT_WINDOW_SECONDS`. |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Sliding window size in seconds for HTTP per-IP rate limiting. |
| `RENDER` | *(set on Render)* | When truthy (`1`/`true`/`yes`), `get_client_ip` resolves the leftmost valid IP from `X-Forwarded-For`. |
| `ARTICLE_CACHE_MAX_BYTES` | `157286400` (150 MiB) | Maximum memory budget for compressed cached Wikipedia articles. |
| `ARTICLE_CACHE_TTL_SECONDS` | `21600` (6 hours) | TTL for article, redirect, backlink, and summary caches. |
| `DEBUG_STATS_TOKEN` | *(unset)* | Enables `GET /debug/stats` when non-empty; matched with `hmac.compare_digest`. |

---

## 8. Running & Hosting

### Local Development
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000 --ws websockets --ws-per-message-deflate true
```

### Windows Background Hosting with Cloudflare Tunnel
The repository includes local hosting scripts targeting `127.0.0.1:8005` mapped via `cloudflared.yml` to `https://wikirace.gouthamsreekumar.dev`:
- **Start silently in background**: run `start.bat` (stops any previous instances, launches `uvicorn` on port `8005` hidden, polls `http://127.0.0.1:8005/health`, then launches `cloudflared tunnel --config cloudflared.yml run wikirace`, writing logs to `logs/`).
- **Stop both**: run `stop.bat`.
- **Start in foreground terminal**: run `start_wikirace.ps1` (cleans up the server when `cloudflared` exits).

### Render Deployment (`render.yaml`)
Configured for Render's `free` plan in `singapore` (`PYTHON_VERSION=3.11.11`, health check `/health`, `--workers 1 --ws websockets --ws-per-message-deflate true`).

---

## 9. Verification & Testing

- **Full test suite** (uses `FakeClock`, `MockWikiClient`, FastAPI `TestClient`, and headless Chrome/Edge CDP):
  ```bash
  python -m pytest -v
  ```
- **JavaScript syntax checks**:
  ```bash
  node --check static/app.js
  ```
- **Live Wikipedia load & payload benchmark**:
  ```bash
  python scripts/load_test.py
  ```
