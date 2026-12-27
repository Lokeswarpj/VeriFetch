"""Privacy-safe local JSONL trace logger for /find, /inspect, and /open diagnostics.

Strict privacy invariant:
  - Never logs account objects, cookies, headers, passwords, bearer tokens, or private resume handles.
  - Enabled only when TRACE_REQUESTS=1 (disabled by default).
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any


class RequestTracer:
    """Thread-safe append-only JSONL tracer."""

    def __init__(self, path: Path | str, enabled: bool = False) -> None:
        self.path = Path(path)
        self.enabled = enabled
        self._lock = threading.Lock()
        if self.enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, endpoint: str, payload: dict[str, Any]) -> None:
        if not self.enabled:
            return
        entry: dict[str, Any] = {
            "ts": dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds"),
            "endpoint": endpoint,
        }
        # Belt-and-suspenders guard against accidentally passing secret fields
        forbidden = {"account", "password", "cookie", "cookies", "authorization", "headers", "token", "bearer", "api_key", "resume", "handle"}
        for k, v in payload.items():
            if k.lower() in forbidden:
                continue
            entry[k] = v
        line = json.dumps(entry, ensure_ascii=False, default=str)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
        except OSError:
            # Never break request handling because of trace I/O
            pass
