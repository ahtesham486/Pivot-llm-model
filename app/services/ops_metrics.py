"""Bounded in-process metrics (cache hit rate, LLM latency/tokens).

Fixed-size counters only — no per-user/per-request growth, so this cannot
leak memory over weeks of uptime. Durable history stays in llm_calls.
"""

import threading
from collections import defaultdict

_lock = threading.Lock()
_counters: dict[str, int] = defaultdict(int)
_latency: dict[str, list[float]] = defaultdict(lambda: [0.0, 0])  # sum, n


def inc(name: str, amount: int = 1) -> None:
    with _lock:
        _counters[name] += amount


def observe_latency(name: str, ms: float) -> None:
    with _lock:
        slot = _latency[name]
        slot[0] += ms
        slot[1] += 1


def snapshot() -> dict:
    with _lock:
        counters = dict(_counters)
        latency = {
            k: {"avg_ms": round(v[0] / v[1], 1) if v[1] else None, "count": int(v[1])}
            for k, v in _latency.items()
        }
    hits = counters.get("llm_cache_hit", 0)
    misses = counters.get("llm_cache_miss", 0)
    total = hits + misses
    d_hit = counters.get("daily3_package_hit", 0)
    d_total = d_hit + counters.get("daily3_package_miss", 0)
    return {
        "counters": counters,
        "latency": latency,
        "llm_cache_hit_rate": round(hits / total, 4) if total else None,
        "daily3_cache_hit_rate": round(d_hit / d_total, 4) if d_total else None,
    }


def reset() -> None:  # tests
    with _lock:
        _counters.clear()
        _latency.clear()
