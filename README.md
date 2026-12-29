# WikiRace

Real-time multiplayer Wikipedia speedrun game for friends, built with FastAPI, native WebSockets, `httpx` (HTTP/2), `lxml`, Pydantic, and vanilla HTML/CSS/JS.

## Features

- **Multiplayer rooms** (up to 8 players, 6-character room codes, invite links).
- **Host-configured races**: pick Start and Target Wikipedia articles manually (debounced `opensearch`) or roll validated Random articles (rejects disambiguation pages, redirects, list pages, `< 15` outgoing links, and low-backlink targets).
- **Synchronized countdown**: server prefetches the start article and broadcasts `countdown_started` with an absolute server `start_at` timestamp.
- **Authoritative anti-cheat engine**: per-room `asyncio.Lock`, `lxml` allowlist HTML sanitization, link-set extraction from sanitized HTML, and strict move verification.
- **Resilient WebSockets**: 25s server heartbeat, exponential-backoff client auto-reconnect, 60s reconnect grace window, `leave_room` handling, automatic host reassignment, and abandonment detection.
- **Fast article rendering**: sandboxed `iframe` reused in place across moves, Wikipedia-styled white theme, `[hide]`/`[show]` collapsibles, sticky desktop TOC + mobile drawer, and bounded hover/touch link prefetching.

## WebSocket Message Schema

Endpoint: `ws(s)://<host>/ws/{room_code}?username={username}`

### Client -> Server
- `{"type": "pong"}` — Heartbeat reply.
- `{"type": "update_config", "slot": "start" | "end", "mode": "manual" | "random", "title": "..."}` — Host lobby config update (triggers background start-article prefetch).
- `{"type": "reroll_article", "slot": "start" | "end"}` — Host random re-roll.
- `{"type": "start_game"}` — Host starts countdown.
- `{"type": "move", "title": "..."}` — Validated forward-only article move.
- `{"type": "prefetch", "title": "..."}` — Silent hover (`120 ms`) / touch hint sent during `RUNNING`. Ignored silently if not in the player's current allowed-link set, wrong state, `> 3` in-flight per player, or `> 10/s` per room. Never sends a response, changes `clicks`, or broadcasts.
- `{"type": "leave_room"}` — Permanently leave the room in any state.
- `{"type": "play_again"}` — Host returns finished room to lobby.

## Local Setup & Run

1. **Create & activate a virtual environment** (Python 3.11+):
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # macOS/Linux:
   source .venv/bin/activate
   ```

2. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

3. **Run the test suite** (mocked Wikipedia calls + headless browser DOM checks):
   ```bash
   python -m pytest -v
   ```

4. **Start the server locally**:
   ```bash
   uvicorn app.main:app --reload --port 8000 --ws websockets --ws-per-message-deflate true
   ```
   Open [http://localhost:8000](http://localhost:8000) in your browser.

## Deploy on Render (Free Tier)

This repository includes `render.yaml` configured for Render's free web service tier:

- **Region**: `singapore` *(note: Render requires the region to be chosen when creating the service; it cannot be changed after creation).*
- **Runtime**: Python 3 (`PYTHON_VERSION=3.11.11`)
- **Build Command**: `pip install -r requirements.txt`
- **Start Command**: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1 --ws websockets --ws-per-message-deflate true` *(single worker required because room state is in-memory)*
- **Health Check Path**: `/health`
- **Optional Env Vars**:
  - `ARTICLE_CACHE_MAX_BYTES` (default `157286400` = 150 MB)
  - `ARTICLE_CACHE_TTL_SECONDS` (default `21600` = 6 hours)
  - `DEBUG_STATS_TOKEN` (if set, enables `GET /debug/stats`)

## Performance

Measured locally using [scripts/load_test.py](file:///d:/WikiRace/scripts/load_test.py) (8 concurrent players × 10 moves each starting from `"India"` against live Wikipedia, before vs after optimization):

| Metric | Baseline (Before) | Optimized (After) |
|---|---|---|
| Cold boot import time | 985.2 ms | 858.4 ms |
| `"India"` parse/sanitize | 1,112.6 ms (BeautifulSoup) | 196.7 ms (`lxml` in worker thread) |
| `"India"` gzipped HTML / WS deflated | 283.9 KB | 236.6 KB HTTP gzip / 238.1 KB WS deflate |
| 8-player × 10-move total race time | 28.31 s | 8.43 s |
| Client move latency (`p50` / `p95`) | 1,348.7 ms / 4,505.8 ms | 216.0 ms / 968.6 ms |
| Server cold move (`p50` / `p95`) | 1,619.8 ms / 4,728.1 ms | 367.6 ms / 1,079.1 ms |
| Server warm move (`p50` / `p95`) | 25.8 ms / 39.6 ms | 30.7 ms / 47.0 ms |
| Event-loop lag (`p95` / `max`) | 325.00 ms / 1,575.00 ms | 43.00 ms / 294.00 ms |
| Cache memory (~48–56 entries) | 30.19 MB (uncompressed) | 3.06 MB (`zlib` compressed) |
| Process RSS memory | — | 103.11 MB |
| Client in-place iframe swap (`Albert Einstein` / `Inception`) | — | 162 ms / 77 ms |

### Reading `/debug/stats`

Set `DEBUG_STATS_TOKEN=<secret>` and query:
```bash
curl -H "Authorization: Bearer <secret>" https://<your-host>/debug/stats
```
Fields returned:
- `cache_hits`, `cache_misses`, `cache_hit_rate`, `cache_entries`, `cache_bytes`, `cache_max_bytes`
- `in_flight_fetches` (active single-flight Wikipedia fetches)
- `self_hosted_wiki_css` (whether the daily self-hosted Wikipedia stylesheet bundle is active)
- `event_loop_lag_ms`, `event_loop_lag_p95_ms`, `event_loop_lag_max_ms`
- `rss_bytes`, `rss_mb`
- `recent_moves` (per-move `wiki_fetch_ms`, `parse_sanitize_ms`, `link_extract_ms`, `toc_extract_ms`, `json_serialize_ms`, `ws_send_ms`, `total_ms`)
