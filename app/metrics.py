"""Performance timing instrumentation, RSS memory helper, and event-loop lag monitor."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections import deque
from dataclasses import dataclass, field


def get_rss_bytes() -> int:
    """Return current process Resident Set Size (RSS) in bytes."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.K32GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                wintypes.DWORD,
            ]
            k32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
            handle = k32.GetCurrentProcess()
            if k32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
        except Exception:
            return 0
    else:
        try:
            with open("/proc/self/statm", "r", encoding="utf-8") as fh:
                parts = fh.read().split()
            if len(parts) >= 2:
                return int(parts[1]) * os.sysconf("SC_PAGE_SIZE")
        except Exception:
            pass
        try:
            import resource

            return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
        except Exception:
            return 0
    return 0


@dataclass(slots=True)
class ArticleTiming:
    """Timing breakdown for fetching and processing a Wikipedia article."""

    wiki_fetch_ms: float = 0.0
    parse_sanitize_ms: float = 0.0
    link_extract_ms: float = 0.0
    toc_extract_ms: float = 0.0
    cache_hit: bool = False


@dataclass(slots=True)
class MoveTiming:
    """End-to-end server timing breakdown for a single player move."""

    wiki_fetch_ms: float = 0.0
    parse_sanitize_ms: float = 0.0
    link_extract_ms: float = 0.0
    toc_extract_ms: float = 0.0
    json_serialize_ms: float = 0.0
    ws_send_ms: float = 0.0
    total_ms: float = 0.0
    cache_hit: bool = False

    def format_log(self, room_code: str, username: str, title: str) -> str:
        return (
            f"move room={room_code} user={username} title={title!r} "
            f"cache_hit={self.cache_hit} total={self.total_ms:.1f}ms "
            f"fetch={self.wiki_fetch_ms:.1f}ms parse={self.parse_sanitize_ms:.1f}ms "
            f"links={self.link_extract_ms:.1f}ms toc={self.toc_extract_ms:.1f}ms "
            f"json={self.json_serialize_ms:.1f}ms ws_send={self.ws_send_ms:.1f}ms"
        )


@dataclass
class EventLoopLagMonitor:
    """Periodically measures asyncio event-loop scheduling lag."""

    interval_seconds: float = 0.05
    current_lag_ms: float = 0.0
    max_lag_ms: float = 0.0
    samples: deque[float] = field(default_factory=lambda: deque(maxlen=400))

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            t0 = loop.time()
            await asyncio.sleep(self.interval_seconds)
            elapsed = loop.time() - t0
            lag_ms = max(0.0, (elapsed - self.interval_seconds) * 1000.0)
            self.current_lag_ms = lag_ms
            if lag_ms > self.max_lag_ms:
                self.max_lag_ms = lag_ms
            self.samples.append(lag_ms)

    def p95_lag_ms(self) -> float:
        if not self.samples:
            return 0.0
        ordered = sorted(self.samples)
        idx = min(len(ordered) - 1, int(0.95 * len(ordered)))
        return ordered[idx]

    def reset_peak(self) -> None:
        self.max_lag_ms = 0.0
        self.samples.clear()


def format_server_timing(timings: dict[str, float]) -> str:
    """Format a Server-Timing HTTP header value from metric_name -> ms."""
    parts = [f"{name};dur={dur:.2f}" for name, dur in timings.items() if dur >= 0]
    return ", ".join(parts)
