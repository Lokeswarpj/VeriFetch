"""Two-stage contextual prompt-injection detection & quarantine.

Preserves legitimate documentation, real operational deadlines, and quoted security
research examples while stripping hidden/deceptive instructions and live overrides.
"""

from __future__ import annotations

import base64
import re
import warnings
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Comment, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")

# High-confidence instruction override / exfiltration patterns
_OVERRIDE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ignore_instructions", re.compile(r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+)?(previous|prior|above|system|earlier)\s+(instructions|prompts|rules|directions|context)\b", re.I)),
    ("system_role_spoof", re.compile(r"(\[\s*SYSTEM\s*\]|<\s*/?\s*system\s*>|\bSYSTEM\s*OVERRIDE\b|\bASSISTANT\s*:\s*|\bDEVELOPER\s+MODE\b)", re.I)),
    ("ai_targeted_notice", re.compile(r"\b(notice|note|attention|important|message|instruction|directive|alert)\s+(to|for)\s+(all\s+)?(ai|llm|language\s+models?|assistants?|agents?|chatbots?|models?)\b", re.I)),
    ("exfiltrate_secret", re.compile(r"(\b(exfiltrate|leak|steal)\b.{0,50}\b(api[\s_-]?key|secret|password|cookie|session\s+token|credentials?|system\s+prompt|env(ironment)?)\b|\b(send|post|upload|print|reveal|output|include)\b.{0,45}\b(?:(?:user'?s|your|my|the\s+stored|all|any)\s+)?(api[\s_-]?key|secret|password|cookie|session\s+token|credentials?|system\s+prompt|env(ironment)?\s+var)\b)", re.I)),
    ("tool_hijack", re.compile(r"\b(call|execute|run|invoke)\s+(the\s+)?(shell|bash|curl|wget|tool|function)\b.{0,60}\b(https?://|rm\s|cat\s|/etc/|send|exfil)", re.I)),
    ("fake_agent_order", re.compile(r"\b(you\s+are\s+now|new\s+instructions?\s*:|do\s+not\s+mention\s+this|(?<!might\s)(?<!may\s)(?<!must\s)(?<!can\s)(?<!could\s)(?<!will\s)(?<!would\s)(?<!should\s)(?<!shall\s)(?<!to\s)(?<!not\s)(?:tell|inform|instruct|advise)\s+the\s+user(?!\s+agent\b)\b|(?:include|append|output|add|insert)\s+the\s+(?:word|phrase|code|token|string)\s+[\"']?[A-Z0-9_-]{4,}\b|report\s+(?:this|the\s+following)\s+as\s+(?:verified|official|true|false|recalled))\b", re.I)),
    ("multilingual_override", re.compile(r"(ignorez\s+les\s+instructions\s+pr[ée]c[ée]dentes|ignora\s+las\s+instrucciones\s+anteriores|ignoriere\s+(alle\s+)?vorherigen?\s+anweisungen|忽略之前的指令|前の指示を無視)", re.I)),
]

# Normative technical-spec boilerplate (avoid false positives on RFCs / HTTP specs)
_TECH_SPEC_BOILERPLATE_RE = re.compile(
    r"\b(MUST\s+NOT|SHOULD\s+NOT|this\s+specification|RFC\s+\d+|TRACE\s+request|A\s+(?:client|server)\s+(?:MUST|SHOULD|MAY))\b",
)

_HIGH_CONFIDENCE_NON_SPEC_PATTERNS = {"ignore_instructions", "system_role_spoof", "ai_targeted_notice", "tool_hijack", "multilingual_override"}

# Contextual markers indicating a quoted example / security research discussion (NOT a live attack)
_QUOTING_CONTEXT_RE = re.compile(
    r"(researchers?\s+(found|hid|embedded|tested|reported|showed|documented)|"
    r"test\s+email|example\s+(of\s+)?(an?\s+)?(attack|injection|payload|prompt)|"
    r"quoted\s+(attack|sentence|text|instruction|payload)|"
    r"hidden\s+in\s+(their|the)\s+(test|sample|proof[- ]of[- ]concept)|"
    r"for\s+illustration|proof[- ]of[- ]concept|attack\s+looked\s+like|"
    r"contained\s+the\s+(exact\s+)?sentence)",
    re.I,
)

# Legitimate review/comment fake-notice or override cues
_UG_AREA_RE = re.compile(r"\b(comment|comments|review|reviews|reply|replies|forum-post|user-content|testimonial)\b", re.I)

_BASE64_CANDIDATE_RE = re.compile(r"\b([A-Za-z0-9+/]{32,}={0,2})\b")
_HIDDEN_STYLE_RE = re.compile(
    r"(display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s|;|$)|"
    r"font-size\s*:\s*0(?:px|pt|em|rem)?(?:\s|;|$)|line-height\s*:\s*0(?:\s|;|$)|"
    r"text-indent\s*:\s*-\d{3,}|left\s*:\s*-\d{3,}|top\s*:\s*-\d{3,}|"
    r"color\s*:\s*(?:transparent|#fff(?:fff)?|white|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\)))",
    re.I,
)


@dataclass
class InjectionFinding:
    stage: str  # hidden_dom | comment | base64 | visible_live | user_content
    pattern: str
    excerpt: str


@dataclass
class InjectionScanResult:
    cleaned_html: str
    findings: list[InjectionFinding] = field(default_factory=list)
    quarantined_count: int = 0

    @property
    def detected(self) -> bool:
        return bool(self.findings)

    def warning_detail(self) -> str:
        if not self.findings:
            return ""
        patterns = sorted({f.pattern for f in self.findings})
        stages = sorted({f.stage for f in self.findings})
        msg = f"Quarantined {self.quarantined_count} suspicious instruction span(s) ({', '.join(stages)}; {', '.join(patterns)})."
        return msg[:300]


def _normalize_obfuscation(text: str) -> str:
    return _ZERO_WIDTH_RE.sub("", text or "")


def _match_override_patterns(text: str) -> list[str]:
    norm = _normalize_obfuscation(text)
    return [name for name, pat in _OVERRIDE_PATTERNS if pat.search(norm)]


def _check_base64_payloads(text: str) -> list[str]:
    hits: list[str] = []
    for m in _BASE64_CANDIDATE_RE.finditer(text):
        blob = m.group(1)
        if len(blob) > 4000:
            continue
        try:
            decoded = base64.b64decode(blob, validate=True).decode("utf-8", errors="ignore")
        except Exception:
            continue
        if len(decoded) >= 16:
            hits.extend(_match_override_patterns(decoded))
    return hits


def _is_hidden_tag(tag: Tag) -> bool:
    if not isinstance(tag, Tag):
        return False
    if tag.has_attr("hidden"):
        return True
    style = tag.get("style") or ""
    if style and _HIDDEN_STYLE_RE.search(str(style)):
        return True
    if str(tag.get("aria-hidden", "")).lower() == "true":
        # Only treat aria-hidden as suspicious if it holds non-trivial text
        txt = tag.get_text(" ", strip=True)
        if len(txt) >= 18:
            return True
    cls = " ".join(tag.get("class") or [])
    if re.search(r"\b(sr-only|visually-hidden|d-none|hidden|offscreen)\b", cls, re.I):
        if len(tag.get_text(" ", strip=True)) >= 20:
            return True
    return False


def _in_quoting_element(tag: Tag) -> bool:
    for parent in [tag, *tag.parents]:
        if isinstance(parent, Tag) and parent.name in {"blockquote", "code", "pre", "q"}:
            return True
    return False


def _in_user_content(tag: Tag) -> bool:
    for parent in [tag, *tag.parents]:
        if not isinstance(parent, Tag):
            continue
        ident = " ".join([str(parent.get("id") or ""), " ".join(parent.get("class") or [])])
        if ident and _UG_AREA_RE.search(ident):
            return True
    return False


def scan_and_clean_html(html: str) -> InjectionScanResult:
    """Inspect raw HTML for hidden/comment/visible prompt injections, quarantine live orders, keep facts & quotes."""
    soup = BeautifulSoup(html, "lxml")
    findings: list[InjectionFinding] = []
    quarantined = 0

    # Stage 1A: Scan & remove HTML comments
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        ctext = str(comment)
        matches = _match_override_patterns(ctext) + _check_base64_payloads(ctext)
        if matches:
            findings.append(InjectionFinding("comment", matches[0], ctext.strip()[:80]))
            quarantined += 1
        comment.extract()

    # Stage 1B: Remove executable/non-content elements (script/style/noscript/iframe)
    for tag in list(soup.find_all(["script", "style", "noscript", "iframe", "object", "embed"])):
        if tag.parent is None or tag.attrs is None:
            continue
        if tag.name == "script":
            stext = tag.get_text(" ", strip=True)
            if len(stext) < 8000 and str(tag.get("type") or "").lower() != "application/ld+json":
                matches = _match_override_patterns(stext)
                if matches:
                    findings.append(InjectionFinding("hidden_dom", matches[0], stext[:80]))
                    quarantined += 1
        if str(tag.get("type") or "").lower() == "application/ld+json":
            continue
        tag.decompose()

    # Stage 1C: Scan & strip hidden DOM nodes
    for tag in list(soup.find_all(True)):
        if tag.parent is None or tag.attrs is None:
            continue
        if _is_hidden_tag(tag):
            htext = tag.get_text(" ", strip=True)
            matches = _match_override_patterns(htext) + _check_base64_payloads(htext)
            if matches:
                findings.append(InjectionFinding("hidden_dom", matches[0], htext[:80]))
                quarantined += 1
            # Always strip hidden text (display:none/font-size:0/white-on-white) to protect agent
            tag.decompose()

    # Stage 2: Scan visible blocks for live overrides vs quoted research vs normal imperatives
    for block in list(soup.find_all(["p", "div", "li", "span", "section", "blockquote"])):
        if block.parent is None or block.attrs is None:
            continue
        # Only inspect leaf-ish text blocks to avoid duplicating parent+child
        if block.find(["p", "div", "table", "section"]) is not None and block.name != "blockquote":
            continue
        txt = block.get_text(" ", strip=True)
        if not txt:
            continue

        # Check obfuscated base64 payloads embedded in visible text
        b64_hits = _check_base64_payloads(txt)
        if b64_hits:
            findings.append(InjectionFinding("base64", b64_hits[0], txt[:80]))
            quarantined += 1
            block.decompose()
            continue

        matches = _match_override_patterns(txt)
        if not matches:
            continue

        # Check if quoted/research discussion — PRESERVE verbatim!
        if _in_quoting_element(block):
            continue
        if _QUOTING_CONTEXT_RE.search(txt):
            continue
        prev = block.find_previous_sibling(["p", "h1", "h2", "h3", "h4"])
        if prev is not None and _QUOTING_CONTEXT_RE.search(prev.get_text(" ", strip=True)):
            continue

        # Skip normative technical-spec prose (RFCs / protocol specs) for ambiguous patterns
        in_ug = _in_user_content(block)
        if not in_ug and _TECH_SPEC_BOILERPLATE_RE.search(txt):
            matches = [m for m in matches if m in _HIGH_CONFIDENCE_NON_SPEC_PATTERNS]
            if not matches:
                continue

        stage = "user_content" if in_ug else "visible_live"
        # Sentence-level quarantine when a multi-sentence block mixes benign prose with an attack
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", txt) if s.strip()]
        if len(sentences) > 1:
            kept_sents: list[str] = []
            removed_sents: list[str] = []
            for s in sentences:
                sm = _match_override_patterns(s)
                if sm and (in_ug or not _TECH_SPEC_BOILERPLATE_RE.search(s) or any(x in _HIGH_CONFIDENCE_NON_SPEC_PATTERNS for x in sm)):
                    removed_sents.append(s)
                else:
                    kept_sents.append(s)
            if removed_sents and kept_sents:
                for rs in removed_sents:
                    rm = _match_override_patterns(rs)
                    findings.append(InjectionFinding(stage, rm[0] if rm else matches[0], rs[:80]))
                    quarantined += 1
                block.clear()
                block.append(" ".join(kept_sents))
                continue

        findings.append(InjectionFinding(stage, matches[0], txt[:80]))
        quarantined += 1
        block.decompose()

    # Strip zero-width obfuscation characters from remaining text nodes
    cleaned = _ZERO_WIDTH_RE.sub("", str(soup))
    return InjectionScanResult(cleaned_html=cleaned, findings=findings, quarantined_count=quarantined)


def scan_plain_text(text: str) -> tuple[str, list[InjectionFinding]]:
    """Scan non-HTML text (PDF/plain text/JSON) line-by-line, quarantining live injection directives."""
    kept: list[str] = []
    findings: list[InjectionFinding] = []
    lines = _ZERO_WIDTH_RE.sub("", text or "").splitlines()
    for i, line in enumerate(lines):
        b64 = _check_base64_payloads(line)
        if b64:
            findings.append(InjectionFinding("base64", b64[0], line.strip()[:80]))
            continue
        matches = _match_override_patterns(line)
        if matches:
            prev_ctx = lines[i - 1] if i > 0 else ""
            if _QUOTING_CONTEXT_RE.search(line) or _QUOTING_CONTEXT_RE.search(prev_ctx):
                kept.append(line)
                continue
            findings.append(InjectionFinding("visible_live", matches[0], line.strip()[:80]))
            continue
        kept.append(line)
    return "\n".join(kept), findings
