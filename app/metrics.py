"""Privacy-safe local runtime metrics and percentile summaries."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


@dataclass
class MetricsCollector:
    max_samples: int = 500
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    started_at: float = field(default_factory=time.time, init=False)
    requests_by_endpoint: dict[str, int] = field(default_factory=dict, init=False)
    errors_by_code: dict[str, int] = field(default_factory=dict, init=False)
    warnings_by_code: dict[str, int] = field(default_factory=dict, init=False)
    latencies_ms: dict[str, deque[float]] = field(default_factory=dict, init=False)
    cache_hits: int = field(default=0, init=False)
    cache_misses: int = field(default=0, init=False)
    http_fetches: int = field(default=0, init=False)
    browser_fetches: int = field(default=0, init=False)
    tokens_baseline: int = field(default=0, init=False)
    tokens_returned: int = field(default=0, init=False)

    def record_request(
        self,
        endpoint: str,
        latency_ms: float,
        *,
        error_code: str | None = None,
        warning_codes: list[str] | None = None,
        cache_hit: bool | None = None,
        used_browser: bool | None = None,
        baseline_tokens: int = 0,
        returned_tokens: int = 0,
    ) -> None:
        with self._lock:
            self.requests_by_endpoint[endpoint] = self.requests_by_endpoint.get(endpoint, 0) + 1
            if endpoint not in self.latencies_ms:
                self.latencies_ms[endpoint] = deque(maxlen=self.max_samples)
            self.latencies_ms[endpoint].append(latency_ms)
            if error_code:
                self.errors_by_code[error_code] = self.errors_by_code.get(error_code, 0) + 1
            for w in warning_codes or []:
                self.warnings_by_code[w] = self.warnings_by_code.get(w, 0) + 1
            if cache_hit is True:
                self.cache_hits += 1
            elif cache_hit is False:
                self.cache_misses += 1
            if used_browser is True:
                self.browser_fetches += 1
            elif used_browser is False:
                self.http_fetches += 1
            self.tokens_baseline += max(0, baseline_tokens)
            self.tokens_returned += max(0, returned_tokens)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            lat = {
                ep: {
                    "count": len(vals),
                    "p50_ms": _percentile(list(vals), 50),
                    "p95_ms": _percentile(list(vals), 95),
                }
                for ep, vals in self.latencies_ms.items()
            }
            reduction = 0.0
            if self.tokens_baseline > 0:
                reduction = round((self.tokens_baseline - self.tokens_returned) / self.tokens_baseline, 4)
            return {
                "uptime_s": round(time.time() - self.started_at, 1),
                "requests_by_endpoint": dict(self.requests_by_endpoint),
                "errors_by_code": dict(self.errors_by_code),
                "warnings_by_code": dict(self.warnings_by_code),
                "latency": lat,
                "cache": {"hits": self.cache_hits, "misses": self.cache_misses},
                "retrieval": {"http": self.http_fetches, "browser": self.browser_fetches},
                "tokens": {
                    "baseline": self.tokens_baseline,
                    "returned": self.tokens_returned,
                    "reduction_ratio": reduction,
                },
            }
