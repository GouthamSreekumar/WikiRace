"""Load test and payload benchmark for WikiRace (Step 0 baseline & Step 8 verification)."""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import random
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx
import websockets

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.wiki import USER_AGENT, WIKI_REST_HTML_URL, sanitize_article_document, title_to_slug


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(pct * len(ordered)))
    return ordered[idx]


async def measure_payloads() -> None:
    """Measure raw HTML, sanitized HTML, and gzipped sizes for 3 articles."""
    print("=== Payload Size Benchmark ===")
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT},
        timeout=httpx.Timeout(15.0, connect=5.0),
        follow_redirects=True,
    ) as client:
        for title in ("India", "Albert Einstein", "Banana"):
            t0 = time.perf_counter()
            resp = await client.get(WIKI_REST_HTML_URL.format(slug=title_to_slug(title)))
            fetch_ms = (time.perf_counter() - t0) * 1000.0
            raw_bytes = resp.text.encode("utf-8")

            t1 = time.perf_counter()
            _, sanitized, links, _ = sanitize_article_document(resp.text, fallback_title=title)
            parse_ms = (time.perf_counter() - t1) * 1000.0
            san_bytes = sanitized.encode("utf-8")
            gz_bytes = gzip.compress(san_bytes, compresslevel=6)
            print(
                f"  {title:16s} | raw={len(raw_bytes)/1024:7.1f} KB | "
                f"sanitized={len(san_bytes)/1024:7.1f} KB | "
                f"gzip={len(gz_bytes)/1024:6.1f} KB | "
                f"links={len(links):4d} | fetch={fetch_ms:6.1f} ms | parse={parse_ms:6.1f} ms"
            )


def measure_boot_time() -> float:
    """Measure cold import + FastAPI app construction time in a fresh subprocess."""
    code = (
        "import time; t0 = time.perf_counter(); "
        "from app.main import app; "
        "print(round((time.perf_counter() - t0) * 1000.0, 2))"
    )
    out = subprocess.check_output([sys.executable, "-c", code], cwd=str(ROOT_DIR), text=True)
    return float(out.strip())


async def run_player(
    ws_base: str,
    code: str,
    username: str,
    moves_target: int,
    rng: random.Random,
    is_host: bool,
    start_article: str,
    end_article: str,
    cold_latencies: list[float],
    warm_latencies: list[float],
    all_latencies: list[float],
) -> None:
    uri = f"{ws_base}/ws/{code}?username={username}"
    async with websockets.connect(uri, max_size=10_000_000) as ws:
        # Initial room_state (skip any concurrent player_joined arriving before room_state)
        while True:
            msg = json.loads(await ws.recv())
            if msg["type"] == "room_state":
                break
            if msg["type"] == "error":
                raise RuntimeError(f"{username} join error: {msg}")

        if is_host:
            # Wait until all players have joined before starting
            seen_players = len(msg.get("players", []))
            while seen_players < int(os.environ.get("LOADTEST_PLAYERS", "8")):
                m = json.loads(await ws.recv())
                if m["type"] in ("player_joined", "room_state"):
                    seen_players = len(m.get("players", []))
                elif m["type"] == "ping":
                    await ws.send(json.dumps({"type": "pong"}))
            await ws.send(
                json.dumps(
                    {
                        "type": "update_config",
                        "slot": "start",
                        "mode": "manual",
                        "title": start_article,
                    }
                )
            )
            await ws.send(
                json.dumps(
                    {
                        "type": "update_config",
                        "slot": "end",
                        "mode": "manual",
                        "title": end_article,
                    }
                )
            )
            # Wait for both config_updated broadcasts
            for _ in range(30):
                m = json.loads(await ws.recv())
                if m["type"] == "config_updated" and m.get("start") and m.get("end"):
                    break
                if m["type"] == "error":
                    raise RuntimeError(f"Host config error: {m}")
            await ws.send(json.dumps({"type": "start_game"}))

        # Wait for game_started
        current_links: list[str] = []
        while True:
            m = json.loads(await ws.recv())
            if m["type"] == "ping":
                await ws.send(json.dumps({"type": "pong"}))
            elif m["type"] == "game_started":
                current_links = _extract_links_from_html(m["article"]["html"])
                break
            elif m["type"] == "game_over":
                return

            # Execute up to moves_target valid moves
        for _ in range(moves_target):
            if not current_links:
                break
            # Pick from top 15 links so players overlap and exercise both cold & warm paths
            pool = [lnk for lnk in current_links[:15] if lnk != end_article]
            choice = rng.choice(pool or current_links)

            t0 = time.perf_counter()
            await ws.send(json.dumps({"type": "move", "title": choice}))

            while True:
                m = json.loads(await ws.recv())
                if m["type"] == "ping":
                    await ws.send(json.dumps({"type": "pong"}))
                elif m["type"] == "move_accepted":
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    all_latencies.append(dt_ms)
                    current_links = _extract_links_from_html(m["article"]["html"])
                    break
                elif m["type"] == "game_over":
                    return
                elif m["type"] == "error":
                    break


def _extract_links_from_html(html: str) -> list[str]:
    import re

    return re.findall(r'data-wiki-title="([^"]+)"', html)


async def run_load_test(players: int = 8, moves: int = 10) -> None:
    port = _free_port()
    token = "loadtest-secret"
    env = dict(os.environ)
    env["DEBUG_STATS_TOKEN"] = token

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
            "--ws",
            "websockets",
            "--ws-per-message-deflate",
            "true",
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10.0) as client:
            for _ in range(50):
                try:
                    if (await client.get("/health")).status_code == 200:
                        break
                except Exception:
                    await asyncio.sleep(0.15)

            room_code = (await client.post("/api/rooms")).json()["code"]
            ws_base = f"ws://127.0.0.1:{port}"
            rng = random.Random(42)

            all_latencies: list[float] = []
            cold_latencies: list[float] = []
            warm_latencies: list[float] = []

            os.environ["LOADTEST_PLAYERS"] = str(players)
            tasks = [
                run_player(
                    ws_base=ws_base,
                    code=room_code,
                    username=f"racer{i}",
                    moves_target=moves,
                    rng=random.Random(42 + i),
                    is_host=(i == 0),
                    start_article="India",
                    end_article="Antarctica",
                    cold_latencies=cold_latencies,
                    warm_latencies=warm_latencies,
                    all_latencies=all_latencies,
                )
                for i in range(players)
            ]
            t_race = time.perf_counter()
            await asyncio.gather(*tasks)
            race_sec = time.perf_counter() - t_race

            stats = (
                await client.get("/debug/stats", params={"token": token})
            ).json()

            # Classify recorded recent moves + full client latencies
            print("=== 8-Player x 10-Move Load Test ===")
            print(f"  Completed moves: {len(all_latencies)} in {race_sec:.2f}s")
            if all_latencies:
                print(
                    f"  Client move latency: p50={percentile(all_latencies, 0.50):.1f} ms | "
                    f"p95={percentile(all_latencies, 0.95):.1f} ms | "
                    f"max={max(all_latencies):.1f} ms"
                )
            recent = stats.get("recent_moves", [])
            warm_srv = [m["total_ms"] for m in recent if m["cache_hit"]]
            cold_srv = [m["total_ms"] for m in recent if not m["cache_hit"]]
            if cold_srv:
                print(
                    f"  Server cold sample: p50={percentile(cold_srv, 0.50):.1f} ms | "
                    f"p95={percentile(cold_srv, 0.95):.1f} ms"
                )
            if warm_srv:
                print(
                    f"  Server warm sample: p50={percentile(warm_srv, 0.50):.1f} ms | "
                    f"p95={percentile(warm_srv, 0.95):.1f} ms"
                )
            print(
                f"  Cache: hits={stats['cache_hits']}, misses={stats['cache_misses']}, "
                f"hit_rate={stats['cache_hit_rate']:.2%}, entries={stats['cache_entries']}, "
                f"cache_mb={stats['cache_bytes']/(1024*1024):.2f} MB"
            )
            print(
                f"  Event-loop lag: current={stats['event_loop_lag_ms']:.2f} ms | "
                f"p95={stats['event_loop_lag_p95_ms']:.2f} ms | "
                f"max={stats['event_loop_lag_max_ms']:.2f} ms"
            )
            print(f"  RSS memory: {stats['rss_mb']:.2f} MB ({stats['rss_bytes']} bytes)")
            print(f"  Self-hosted Wiki CSS active: {stats.get('self_hosted_wiki_css')}")

            # Measure WebSocket per-message deflate negotiation & India compressed frame size
            import zlib
            from app.wiki import WikiClient

            w = WikiClient()
            india_art = await w.get_article("India")
            await w.close()
            ws_json = json.dumps(
                {
                    "type": "game_started",
                    "article": {
                        "title": india_art.canonical_title,
                        "html": india_art.html,
                        "stylesheets": list(india_art.stylesheets),
                    },
                }
            ).encode("utf-8")
            deflate_obj = zlib.compressobj(6, zlib.DEFLATED, -15)
            ws_deflated = deflate_obj.compress(ws_json) + deflate_obj.flush(zlib.Z_SYNC_FLUSH)
            async with websockets.connect(f"{ws_base}/ws/{room_code}?username=deflate_probe") as probe_ws:
                ext = probe_ws.response.headers.get("sec-websocket-extensions", "") if hasattr(probe_ws, "response") and probe_ws.response else ""
                print(
                    f"  WS permessage-deflate: negotiated={ext!r} | "
                    f"India WS JSON={len(ws_json)/1024:.1f} KB -> deflated={len(ws_deflated)/1024:.1f} KB"
                )
    finally:
        proc.terminate()
        proc.wait(timeout=5)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--players", type=int, default=8)
    parser.add_argument("--moves", type=int, default=10)
    parser.add_argument("--skip-payloads", action="store_true")
    args = parser.parse_args()

    boot_ms = measure_boot_time()
    print(f"=== Cold Boot Import Time: {boot_ms:.1f} ms ===")
    if not args.skip_payloads:
        await measure_payloads()
    await run_load_test(players=args.players, moves=args.moves)


if __name__ == "__main__":
    asyncio.run(main())
