"""Strict Pydantic models & serialization caps for Produck agent-search/1."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

CONTRACT_VERSION = "agent-search/1"

FIND_MAX_BYTES = 65_536
INSPECT_MAX_BYTES = 65_536
OPEN_MAX_BYTES = 262_144

MAX_RESULTS = 10
MAX_OUTLINE = 200
MAX_WHY_CHARS = 300
MAX_WARNING_DETAIL_CHARS = 300
MAX_SLICE_ID_CHARS = 200

SliceKind = Literal["section", "table", "chart"]
WarningCode = Literal["login_required", "not_found", "outdated", "injection", "partial", "other"]
ErrorCode = Literal["unsupported", "blocked", "not_found", "internal"]

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_valid_http_url(value: str) -> bool:
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def is_valid_iso_date(value: str) -> bool:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return False
    try:
        dt.date.fromisoformat(value)
        return True
    except ValueError:
        return False


def clamp_text(text: str, max_chars: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    return cleaned[: max_chars - 3].rstrip() + "..."


def redact_secrets(text: str, account: AccountInput | None = None, extra_secrets: tuple[str, ...] = ()) -> str:
    if not text:
        return ""
    out = text
    secrets: list[str] = list(extra_secrets)
    if account is not None:
        secrets.extend([account.password, account.cookie, account.username])
    for secret in secrets:
        if secret and len(secret) >= 3:
            out = out.replace(secret, "[REDACTED]")
    out = re.sub(r"(?i)(cookie|authorization|set-cookie)\s*[:=]\s*[^\s;,]+", r"\1=[REDACTED]", out)
    out = re.sub(r"(?i)(password|passwd|api[_-]?key|token|secret)\s*[:=]\s*[^\s&,;\"']+", r"\1=[REDACTED]", out)
    return out


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False)


class AccountInput(StrictModel):
    username: str
    password: str
    login_url: str
    cookie: str

    def __repr__(self) -> str:
        return "AccountInput(username='[REDACTED]', password='[REDACTED]', login_url=<redacted>, cookie='[REDACTED]')"

    def __str__(self) -> str:
        return self.__repr__()

    def scope_hash(self, origin: str) -> str:
        """Non-reversible SHA-256 scope identifier isolating snapshots per (origin, account)."""
        if not any([self.username, self.password, self.cookie]):
            return ""
        material = f"{origin.lower()}|{self.login_url.strip()}|{self.username}|{hashlib.sha256(self.cookie.encode('utf-8')).hexdigest()}"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]

    def has_credentials(self) -> bool:
        return bool((self.cookie and self.cookie.strip()) or (self.username and self.password))


class FreshnessInput(StrictModel):
    max_age_days: StrictInt = Field(gt=0)


class SourceInput(StrictModel):
    search_url: str

    @field_validator("search_url")
    @classmethod
    def _validate_search_url(cls, v: str) -> str:
        if not is_valid_http_url(v):
            raise ValueError("search_url must be a valid HTTP(S) URL")
        return v


class FindRequest(StrictModel):
    contract: Literal["agent-search/1"]
    query: str
    role: str | None
    freshness: FreshnessInput | None
    source: SourceInput | None = None
    account: AccountInput | None = None


class FindResult(StrictModel):
    url: str
    title: str
    date: str | None
    trust: float = Field(ge=0.0, le=1.0)
    why: str = Field(max_length=MAX_WHY_CHARS)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        if not is_valid_http_url(v):
            raise ValueError("url must be an HTTP(S) URL")
        return v

    @field_validator("date")
    @classmethod
    def _validate_date(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not is_valid_iso_date(v):
            raise ValueError("date must be a real YYYY-MM-DD calendar date or null")
        return v

    @field_validator("trust")
    @classmethod
    def _validate_trust(cls, v: float) -> float:
        if isinstance(v, bool):
            raise ValueError("trust must be a number between 0 and 1")
        fv = float(v)
        if not (0.0 <= fv <= 1.0):
            raise ValueError("trust must be between 0 and 1")
        return round(fv, 4)


class FindResponse(StrictModel):
    results: list[FindResult] = Field(max_length=MAX_RESULTS)


class InspectRequest(StrictModel):
    contract: Literal["agent-search/1"]
    url: str
    query: str
    account: AccountInput | None = None

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        if not is_valid_http_url(v):
            raise ValueError("url must be a valid HTTP(S) URL")
        return v


class WarningItem(StrictModel):
    code: WarningCode
    detail: str = Field(max_length=MAX_WARNING_DETAIL_CHARS)


class OutlineSlice(StrictModel):
    slice_id: str = Field(min_length=1, max_length=MAX_SLICE_ID_CHARS)
    kind: SliceKind
    title: str
    tokens: StrictInt = Field(ge=0)


class InspectResponse(StrictModel):
    outline: list[OutlineSlice] = Field(max_length=MAX_OUTLINE)
    warnings: list[WarningItem] = Field(default_factory=list)


class OpenRequest(StrictModel):
    contract: Literal["agent-search/1"]
    url: str
    slice_id: str = Field(min_length=1, max_length=MAX_SLICE_ID_CHARS)
    account: AccountInput | None = None

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        if not is_valid_http_url(v):
            raise ValueError("url must be a valid HTTP(S) URL")
        return v


class OpenResponse(StrictModel):
    slice_id: str = Field(min_length=1, max_length=MAX_SLICE_ID_CHARS)
    kind: SliceKind
    content: str
    date: str | None
    warnings: list[WarningItem] = Field(default_factory=list)

    @field_validator("date")
    @classmethod
    def _validate_date(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not is_valid_iso_date(v):
            raise ValueError("date must be a real YYYY-MM-DD calendar date or null")
        return v


class ErrorDetail(StrictModel):
    code: ErrorCode
    message: str


class ErrorResponse(StrictModel):
    error: ErrorDetail


def make_warning(code: WarningCode, detail: str) -> WarningItem:
    return WarningItem(code=code, detail=clamp_text(detail, MAX_WARNING_DETAIL_CHARS))


def make_error_payload(code: ErrorCode, message: str, account: AccountInput | None = None) -> dict[str, dict[str, str]]:
    safe_msg = redact_secrets(message, account=account)
    return ErrorResponse(error=ErrorDetail(code=code, message=safe_msg[:500])).model_dump()


def serialize_json_bytes(model: BaseModel) -> bytes:
    return json.dumps(model.model_dump(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def enforce_find_limit(resp: FindResponse, max_bytes: int = FIND_MAX_BYTES) -> bytes:
    results = list(resp.results[:MAX_RESULTS])
    candidate = FindResponse(results=results)
    raw = serialize_json_bytes(candidate)
    while len(raw) > max_bytes and results:
        results.pop()
        raw = serialize_json_bytes(FindResponse(results=results))
    if len(raw) > max_bytes:
        raw = b'{"results":[]}'
    return raw


def enforce_inspect_limit(resp: InspectResponse, max_bytes: int = INSPECT_MAX_BYTES) -> bytes:
    outline = list(resp.outline[:MAX_OUTLINE])
    warnings = list(resp.warnings)
    trimmed = False
    candidate = InspectResponse(outline=outline, warnings=warnings)
    raw = serialize_json_bytes(candidate)
    while len(raw) > max_bytes and outline:
        outline.pop()
        if not trimmed:
            trimmed = True
            warnings.append(make_warning("partial", "Outline trimmed to fit response byte limit."))
        raw = serialize_json_bytes(InspectResponse(outline=outline, warnings=warnings))
    if len(raw) > max_bytes:
        raw = serialize_json_bytes(
            InspectResponse(
                outline=[],
                warnings=[make_warning("partial", "Response trimmed to fit byte limit.")],
            )
        )
    return raw


def enforce_open_limit(resp: OpenResponse, max_bytes: int = OPEN_MAX_BYTES) -> bytes:
    raw = serialize_json_bytes(resp)
    if len(raw) <= max_bytes:
        return raw
    warnings = list(resp.warnings)
    if not any(w.code == "partial" for w in warnings):
        warnings.append(make_warning("partial", "Slice content truncated to fit response byte limit."))
    content = resp.content
    marker = "\n...[truncated to fit byte limit]"
    lo, hi = 0, len(content)
    best = marker.strip()
    while lo <= hi:
        mid = (lo + hi) // 2
        trial = content[:mid] + marker
        trial_bytes = serialize_json_bytes(
            OpenResponse(
                slice_id=resp.slice_id,
                kind=resp.kind,
                content=trial,
                date=resp.date,
                warnings=warnings,
            )
        )
        if len(trial_bytes) <= max_bytes:
            best = trial
            lo = mid + 1
        else:
            hi = mid - 1
    return serialize_json_bytes(
        OpenResponse(
            slice_id=resp.slice_id,
            kind=resp.kind,
            content=best,
            date=resp.date,
            warnings=warnings,
        )
    )


def estimate_tokens(text: str) -> int:
    """Deterministic lightweight token estimate (consistent across baseline and slices)."""
    if not text:
        return 0
    # Roughly ~4 chars/token on prose, bounded cleanly by word+punctuation pieces
    char_est = (len(text) + 3) // 4
    word_est = int(len(text.split()) * 1.3)
    return max(1, (char_est + word_est) // 2)
