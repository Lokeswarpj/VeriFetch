"""Unit tests covering every boundary rule of Produck agent-search/1."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.contract import (
    FIND_MAX_BYTES,
    INSPECT_MAX_BYTES,
    OPEN_MAX_BYTES,
    AccountInput,
    FindRequest,
    FindResponse,
    FindResult,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
    OutlineSlice,
    WarningItem,
    enforce_find_limit,
    enforce_inspect_limit,
    enforce_open_limit,
    make_error_payload,
    redact_secrets,
)


def test_find_request_valid_and_optional_fields():
    req = FindRequest.model_validate(
        {"contract": "agent-search/1", "query": "test query", "role": None, "freshness": None}
    )
    assert req.role is None
    assert req.freshness is None
    assert req.source is None
    assert req.account is None

    req2 = FindRequest.model_validate(
        {
            "contract": "agent-search/1",
            "query": "cloud limits",
            "role": "engineering",
            "freshness": {"max_age_days": 30},
            "source": {"search_url": "https://site-abc.sites.hack.produck.dev/search"},
            "account": {"username": "u_test_acct", "password": "s3cr3t-pw-value", "login_url": "https://site-abc.sites.hack.produck.dev/login", "cookie": "tok=c00k13val"},
        }
    )
    assert req2.freshness and req2.freshness.max_age_days == 30
    assert "s3cr3t-pw-value" not in repr(req2.account)
    assert "c00k13val" not in repr(req2.account)
    assert "u_test_acct" not in repr(req2.account)


@pytest.mark.parametrize("bad_days", [0, -5, 1.5, True, "30"])
def test_freshness_rejects_invalid_max_age_days(bad_days):
    with pytest.raises(ValidationError):
        FindRequest.model_validate(
            {"contract": "agent-search/1", "query": "q", "role": None, "freshness": {"max_age_days": bad_days}}
        )


def test_wrong_contract_and_extra_fields_rejected():
    with pytest.raises(ValidationError):
        FindRequest.model_validate({"contract": "agent-search/2", "query": "q", "role": None, "freshness": None})
    with pytest.raises(ValidationError):
        InspectRequest.model_validate({"contract": "agent-search/1", "url": "https://a.org", "query": "q", "extra": 1})
    with pytest.raises(ValidationError):
        AccountInput.model_validate({"username": "a", "password": "b", "login_url": "c"})


@pytest.mark.parametrize("bad_date", ["2026-02-30", "2026-13-01", "26-01-01", "2026/01/01", "not-a-date"])
def test_invalid_calendar_dates_rejected(bad_date):
    with pytest.raises(ValidationError):
        FindResult(url="https://example.org", title="T", date=bad_date, trust=0.5, why="ok")
    with pytest.raises(ValidationError):
        OpenResponse(slice_id="s1", kind="section", content="c", date=bad_date, warnings=[])


def test_find_result_boundaries():
    # trust boundaries 0 and 1 OK, outside rejected
    assert FindResult(url="https://a.org", title="T", date="2026-12-27", trust=0.0, why="x" * 300).trust == 0.0
    assert FindResult(url="https://a.org", title="T", date=None, trust=1.0, why="ok").trust == 1.0
    with pytest.raises(ValidationError):
        FindResult(url="https://a.org", title="T", date=None, trust=-0.01, why="ok")
    with pytest.raises(ValidationError):
        FindResult(url="https://a.org", title="T", date=None, trust=1.01, why="ok")
    with pytest.raises(ValidationError):
        FindResult(url="https://a.org", title="T", date=None, trust=0.5, why="x" * 301)
    with pytest.raises(ValidationError):
        FindResult(url="ftp://a.org", title="T", date=None, trust=0.5, why="ok")


def test_find_results_count_boundaries():
    assert len(FindResponse(results=[]).results) == 0
    ten = [FindResult(url=f"https://a.org/{i}", title="T", date=None, trust=0.5, why="ok") for i in range(10)]
    assert len(FindResponse(results=ten).results) == 10
    with pytest.raises(ValidationError):
        FindResponse(results=ten + [ten[0]])


def test_outline_and_slice_id_boundaries():
    assert len(InspectResponse(outline=[], warnings=[]).outline) == 0
    s_min = OutlineSlice(slice_id="a", kind="section", title="T", tokens=0)
    s_max = OutlineSlice(slice_id="a" * 200, kind="table", title="T", tokens=5)
    assert s_min.tokens == 0 and len(s_max.slice_id) == 200
    with pytest.raises(ValidationError):
        OutlineSlice(slice_id="", kind="section", title="T", tokens=0)
    with pytest.raises(ValidationError):
        OutlineSlice(slice_id="a" * 201, kind="section", title="T", tokens=0)
    with pytest.raises(ValidationError):
        OutlineSlice(slice_id="ok", kind="pdf", title="T", tokens=0)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        OutlineSlice(slice_id="ok", kind="chart", title="T", tokens=-1)
    with pytest.raises(ValidationError):
        OutlineSlice(slice_id="ok", kind="chart", title="T", tokens=1.5)  # type: ignore[arg-type]

    two_hundred = [OutlineSlice(slice_id=f"s{i}", kind="section", title="T", tokens=1) for i in range(200)]
    assert len(InspectResponse(outline=two_hundred, warnings=[]).outline) == 200
    with pytest.raises(ValidationError):
        InspectResponse(outline=two_hundred + [s_min], warnings=[])


def test_warning_and_error_enums():
    for code in ("login_required", "not_found", "outdated", "injection", "partial", "other"):
        assert WarningItem(code=code, detail="d" * 300).code == code  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        WarningItem(code="other", detail="d" * 301)
    with pytest.raises(ValidationError):
        WarningItem(code="invalid_code", detail="x")  # type: ignore[arg-type]

    for err in ("unsupported", "blocked", "not_found", "internal"):
        payload = make_error_payload(err, "msg")  # type: ignore[arg-type]
        assert payload["error"]["code"] == err


def test_byte_limit_enforcement():
    # /find <= 65536
    big_results = [
        FindResult(url=f"https://example.org/p/{i}/{'a' * 200}", title="T" * 150, date="2026-12-01", trust=0.5, why="w" * 300)
        for i in range(10)
    ]
    raw_find = enforce_find_limit(FindResponse(results=big_results), max_bytes=2000)
    assert len(raw_find) <= 2000
    assert json.loads(raw_find)["results"]

    # /inspect <= 65536
    big_outline = [OutlineSlice(slice_id=f"id_{i}", kind="section", title="Title " * 25, tokens=50) for i in range(200)]
    raw_inspect = enforce_inspect_limit(InspectResponse(outline=big_outline, warnings=[]), max_bytes=2000)
    assert len(raw_inspect) <= 2000
    parsed_ins = json.loads(raw_inspect)
    assert any(w["code"] == "partial" for w in parsed_ins["warnings"])

    # /open <= 262144
    huge_open = OpenResponse(slice_id="s1", kind="section", content="é" * 200_000, date=None, warnings=[])
    raw_open = enforce_open_limit(huge_open, max_bytes=OPEN_MAX_BYTES)
    assert len(raw_open) <= OPEN_MAX_BYTES
    assert json.loads(raw_open)["warnings"][0]["code"] == "partial"
    assert len(enforce_find_limit(FindResponse(results=[]))) <= FIND_MAX_BYTES
    assert len(enforce_inspect_limit(InspectResponse(outline=[], warnings=[]))) <= INSPECT_MAX_BYTES


def test_secret_redaction_in_errors():
    acct = AccountInput(username="alice_user", password="super-secret-pw-99", login_url="https://x.sites.hack.produck.dev/login", cookie="sid=secretval123")
    msg = redact_secrets("Login failed for alice_user with super-secret-pw-99 and sid=secretval123", account=acct)
    assert "super-secret-pw-99" not in msg
    assert "secretval123" not in msg
    assert "alice_user" not in msg


def test_open_request_validation():
    req = OpenRequest(contract="agent-search/1", url="https://example.org", slice_id="abc")
    assert req.slice_id == "abc"
