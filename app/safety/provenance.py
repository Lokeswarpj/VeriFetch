"""Exact provenance metadata helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Provenance:
    url: str
    heading_path: str
    kind: str
    page: int | None = None
    row_range: str | None = None
    doc_date: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "heading_path": self.heading_path,
            "kind": self.kind,
            "page": self.page,
            "row_range": self.row_range,
            "doc_date": self.doc_date,
        }
