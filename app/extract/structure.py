"""Normalized document block model shared by HTML, table, chart, and PDF extractors."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.contract import SliceKind, WarningItem


@dataclass
class ExtractedBlock:
    kind: SliceKind  # section | table | chart
    title: str
    heading_path: str
    content: str
    doc_date: str | None = None
    page: int | None = None
    row_range: str | None = None
    links: list[str] = field(default_factory=list)
    table_rows: list[list[str]] | None = None
    table_header: list[str] | None = None
    table_meta: str = ""
    warnings: list[WarningItem] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)
    # Extended structural & financial metadata (defaults preserve backward compatibility)
    level: int = 1
    parent_index: int | None = None
    footnotes: list[str] = field(default_factory=list)
    units: str = ""
    currency: str = ""
    periods: list[str] = field(default_factory=list)
    is_restated: bool = False
    is_code: bool = False
    chart_data: dict[str, Any] = field(default_factory=dict)
    char_start: int | None = None
    char_end: int | None = None


@dataclass
class ExtractedDocument:
    url: str
    title: str
    doc_date: str | None
    blocks: list[ExtractedBlock]
    full_text: str
    warnings: list[WarningItem] = field(default_factory=list)
