"""Structure-preserving HTML & chart extractor with injection quarantine."""

from __future__ import annotations

import re
import warnings
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning

from app.contract import WarningItem, make_warning
from app.extract.normalize import extract_document_date, normalize_whitespace, parse_iso_date
from app.extract.structure import ExtractedBlock, ExtractedDocument
from app.extract.tables import (
    build_headers,
    expand_table_grid,
    extract_financial_metadata,
    extract_table_context,
    format_table_markdown,
)
from app.safety.injection import scan_and_clean_html

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

_CHROME_TAGS = {"nav", "header", "footer", "aside", "form"}
_CHROME_CLASS_RE = re.compile(
    r"\b(cookie[-_]?banner|cookie[-_]?consent|gdpr|nav[-_]?bar|navbar|sidebar|breadcrumb|social[-_]?share|ad[-_]?slot|advertisement|newsletter[-_]?signup|"
    r"mw-editsection|reflist|references|navbox|vertical-navbox|sistersitebox|ambox|mbox-small|catlinks|printfooter|mw-jump-link|noprint|navheader|navfooter|"
    r"hatnote|shortdescription|vector-page-titlebar|mw-portlet-lang|uls-language-actions|interlanguage-link)\b",
    re.I,
)
_CHROME_ID_RE = re.compile(r"^(toc|catlinks|printfooter|mw-navigation|mw-head|mw-panel|footer|p-lang-btn|vector-page-titlebar)$", re.I)
_NAV_TABLE_CLASS_RE = re.compile(r"\b(navbox|vertical-navbox|ambox|metadata|mbox|mbox-small|sistersitebox)\b", re.I)
_NAV_CELL_RE = re.compile(r"^(prev|previous|next|up|home|chapter\s+\d+|table\s+of\s+contents|\d+\.\d+\..*)$", re.I)
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_WIKI_STOP_HEADING_RE = re.compile(
    r"^(references|notes|external\s+links|further\s+reading|bibliography|see\s+also|citations|sources)$",
    re.I,
)
_GENERIC_TITLES = {"", "overview", "content", "section", "document"}
_DATE_ONLY_RE = re.compile(r"^(?:\d{1,2}\s+[A-Za-z]+\s+\d{4}|[A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})$")
_FOLLOWABLE_TEXT_RE = re.compile(r"\b(update|notice|register|page\s+\d|next|raw\s+results|csv|pdf|filing|10-k|balance\s+sheet|appendix)\b", re.I)


def _is_chrome(tag: Tag) -> bool:
    if not isinstance(tag, Tag):
        return False
    if tag.name in _CHROME_TAGS:
        # Preserve <header> if it contains the sole <h1>
        if tag.name == "header" and tag.find("h1"):
            return False
        return True
    role = str(tag.get("role") or "").lower()
    if role in {"navigation", "banner", "contentinfo", "complementary", "dialog"}:
        return True
    cls = " ".join(tag.get("class") or [])
    tid = str(tag.get("id") or "")
    if tid and _CHROME_ID_RE.match(tid) and tag.name not in {"main", "article", "body", "html"}:
        return True
    if _CHROME_CLASS_RE.search(f"{cls} {tid}"):
        # Guard against accidentally removing main content wrapper
        if tag.name in {"main", "article", "body", "html"}:
            return False
        # Always drop explicit wiki/doc chrome blocks even if they contain citation lists or nav tables
        if re.search(r"\b(mw-editsection|reflist|navbox|vertical-navbox|sistersitebox|ambox|mbox-small|catlinks|printfooter|mw-jump-link|noprint|navheader|navfooter|hatnote|shortdescription|vector-page-titlebar|mw-portlet-lang)\b", f"{cls} {tid}", re.I):
            return True
        if tag.find("table") or len(tag.get_text(" ", strip=True)) > 2500:
            return False
        return True
    return False


def _is_nav_table(table: Tag, headers: list[str], rows: list[list[str]]) -> bool:
    cls = " ".join(table.get("class") or [])
    if _NAV_TABLE_CLASS_RE.search(cls):
        return True
    total_rows = len(rows) + (1 if headers else 0)
    if total_rows <= 2:
        flat_cells = [c.strip() for c in headers] + [c.strip() for r in rows for c in r if c.strip()]
        if flat_cells:
            nav_hits = sum(1 for c in flat_cells if c.lower() in {"prev", "previous", "next", "up", "home"} or _NAV_CELL_RE.match(c))
            if nav_hits >= 2 and any(c.lower() in {"prev", "next", "up", "home"} for c in flat_cells):
                return True
    return False


_WIKI_SKIP_NS_RE = re.compile(r"/wiki/(?:File|Category|Help|Wikipedia|Special|Portal|Template|Talk|Module|MediaWiki):", re.I)


def _render_inline_with_links(tag: Tag, base_url: str, *, preserve_wiki_bridge_links: bool = False) -> str:
    """Render inline HTML text while preserving followable Markdown links [label](absolute_url)."""
    base_host = (urlparse(base_url).hostname or "").lower()
    is_wiki = "wikipedia.org" in base_host
    parts: list[str] = []
    wiki_links_kept = 0
    seen_wiki_urls: set[str] = set()

    def _rec(node) -> None:
        nonlocal wiki_links_kept
        if isinstance(node, NavigableString):
            parts.append(str(node))
            return
        if not isinstance(node, Tag):
            return
        if node.name == "a" and node.get("href"):
            label = " ".join(node.get_text(" ", strip=True).split())
            href = str(node["href"]).strip()
            if not label:
                return
            if href.startswith(("#", "javascript:", "mailto:")):
                parts.append(label)
                return
            abs_url = urljoin(base_url, href)
            parsed = urlparse(abs_url)
            if parsed.scheme not in {"http", "https"}:
                parts.append(label)
                return
            if is_wiki:
                target_host = (parsed.hostname or "").lower()
                is_meta_ns = bool(_WIKI_SKIP_NS_RE.search(parsed.path))
                is_pron = "ipa" in label.lower() or "help:ipa" in parsed.path.lower() or len(label) <= 2
                if is_meta_ns or is_pron:
                    parts.append(label)
                    return
                keep_link = (
                    parsed.path.lower().endswith((".pdf", ".csv"))
                    or ("wikipedia.org" not in target_host)
                    or bool(_FOLLOWABLE_TEXT_RE.search(label))
                )
                # Preserve bridge-entity Wikipedia article links inside Lead & Infobox (up to 14 distinct)
                if not keep_link and preserve_wiki_bridge_links and "en.wikipedia.org" in target_host and parsed.path.startswith("/wiki/"):
                    if abs_url not in seen_wiki_urls and wiki_links_kept < 14:
                        seen_wiki_urls.add(abs_url)
                        wiki_links_kept += 1
                        keep_link = True
                if not keep_link:
                    parts.append(label)
                    return
            parts.append(f"[{label}]({abs_url})")
            return
        for child in node.children:
            _rec(child)

    _rec(tag)
    return " ".join("".join(parts).split())


def _extract_svg_chart_data(el: Tag) -> tuple[str, dict]:
    parts: list[str] = []
    chart_data: dict = {"axes": [], "labels": [], "values": [], "units": ""}
    title_el = el.find("title")
    if title_el and title_el.get_text(strip=True):
        t_txt = title_el.get_text(" ", strip=True)
        chart_data["title"] = t_txt
        parts.append(f"Chart title: {t_txt}")
    desc_el = el.find("desc")
    if desc_el and desc_el.get_text(strip=True):
        d_txt = desc_el.get_text(" ", strip=True)
        chart_data["description"] = d_txt
        parts.append(f"Description: {d_txt}")
    texts = [t.get_text(" ", strip=True) for t in el.find_all("text") if t.get_text(" ", strip=True)]
    if texts:
        deduped: list[str] = []
        for t in texts:
            if not deduped or deduped[-1] != t:
                deduped.append(t)
        chart_data["labels"] = deduped[:120]
        values: list[str] = []
        for t in deduped[:120]:
            if re.search(r"\d", t):
                values.append(t)
            u_m = re.search(r"\b(mwh|kwh|gw|mw|usd|eur|gbp|%|ms|s|mb|gb|tb|dollars?|millions?|billions?)\b", t, re.I)
            if u_m and not chart_data["units"]:
                chart_data["units"] = u_m.group(1)
        chart_data["values"] = values[:60]
        parts.append("Labels/Values: " + " | ".join(deduped[:120]))
    return "\n".join(parts), chart_data


def _extract_svg_chart_text(el: Tag) -> str:
    txt, _ = _extract_svg_chart_data(el)
    return txt


def _extract_links(tag: Tag, base_url: str) -> list[str]:
    out: list[str] = []
    for a in tag.find_all("a", href=True, limit=15):
        href = str(a["href"]).strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        out.append(urljoin(base_url, href))
    return out


def extract_html_document(raw_html: str, url: str) -> ExtractedDocument:
    """Scan for prompt injection, extract structured headings, sections, tables, and charts."""
    # Unwrap SEC EDGAR <DOCUMENT>...<TEXT><html> wrapper around XBRL R*.htm reports
    if "<DOCUMENT>" in raw_html[:200] and "<TEXT>" in raw_html[:600]:
        text_idx = raw_html.find("<TEXT>")
        if text_idx != -1:
            inner = raw_html[text_idx + 6 :]
            end_idx = inner.rfind("</TEXT>")
            if end_idx != -1:
                inner = inner[:end_idx]
            raw_html = inner.strip()
    scan = scan_and_clean_html(raw_html)
    soup = BeautifulSoup(scan.cleaned_html, "lxml")

    warnings: list[WarningItem] = []
    if scan.detected:
        warnings.append(make_warning("injection", scan.warning_detail()))

    title = " ".join((soup.title.string if soup.title and soup.title.string else "").split())
    doc_date = extract_document_date(soup)

    # Remove JSON-LD scripts after extracting dates so they don't pollute text
    for s in soup.find_all("script"):
        s.decompose()

    # Prefer clean article container: MediaWiki #mw-content-text .mw-parser-output strips ALL language/titlebar chrome!
    root: Tag = soup.body or soup
    is_wikipedia_host = "wikipedia.org" in (urlparse(url).hostname or "").lower()
    mw_root = soup.select_one("#mw-content-text .mw-parser-output") if is_wikipedia_host else None
    if mw_root is not None:
        root = mw_root
    else:
        main_candidate = soup.find("main") or soup.find("article")
        if main_candidate is not None:
            m_len = len(main_candidate.get_text(" ", strip=True))
            b_len = len(root.get_text(" ", strip=True))
            if m_len >= 120 or (b_len > 0 and m_len / b_len >= 0.4):
                root = main_candidate

    # Strip chrome carefully
    for tag in list(root.find_all(True)):
        if tag.parent is None:
            continue
        if _is_chrome(tag):
            tag.decompose()

    if not title:
        h1 = soup.find("h1")
        if h1:
            title = " ".join(h1.get_text(" ", strip=True).split())

    heading_stack: list[tuple[int, str]] = []
    blocks: list[ExtractedBlock] = []
    current_parts: list[str] = []
    current_links: list[str] = []
    current_heading_path = title or "Overview"
    current_title = title or "Overview"
    current_level = 1
    pending_date_prefix = ""
    is_wikipedia = "wikipedia.org" in (urlparse(url).hostname or "").lower()
    stop_walk = False

    def _flush_section() -> None:
        nonlocal current_parts, current_links, pending_date_prefix
        text = normalize_whitespace("\n".join(current_parts))
        if text:
            words = text.split()
            if len(words) <= 5 and _DATE_ONLY_RE.match(text):
                pending_date_prefix = text
                current_parts = []
                current_links = []
                return
            if pending_date_prefix:
                text = f"{pending_date_prefix}\n{text}"
                pending_date_prefix = ""
            sec_date = parse_iso_date(text[:400]) or doc_date
            blocks.append(
                ExtractedBlock(
                    kind="section",
                    title=current_title or "Section",
                    heading_path=current_heading_path,
                    content=text,
                    doc_date=sec_date,
                    links=current_links[:12],
                    provenance={"url": url, "heading_path": current_heading_path, "kind": "section"},
                    level=current_level,
                    is_code=("```" in text and len(text.split("```")) >= 3 and len(text.strip()) == len(text.strip())),
                )
            )
        current_parts = []
        current_links = []

    def _update_heading(tag: Tag) -> None:
        nonlocal current_heading_path, current_title, current_level
        level = int(tag.name[1])
        htxt = " ".join(tag.get_text(" ", strip=True).split())
        if not htxt:
            return
        while heading_stack and heading_stack[-1][0] >= level:
            heading_stack.pop()
        heading_stack.append((level, htxt))
        current_title = htxt
        current_level = level
        current_heading_path = " > ".join(h for _, h in heading_stack)

    def _walk(node: Tag) -> None:
        nonlocal stop_walk
        for child in node.children:
            if stop_walk:
                return
            if not isinstance(child, Tag):
                txt = str(child).strip()
                if txt and len(txt) > 1:
                    current_parts.append(txt)
                continue
            name = child.name.lower()
            if name in _HEADING_TAGS:
                _flush_section()
                htxt_chk = " ".join(child.get_text(" ", strip=True).split())
                if is_wikipedia and name == "h2" and _WIKI_STOP_HEADING_RE.match(htxt_chk):
                    stop_walk = True
                    return
                _update_heading(child)
                continue
            if name == "table":
                _flush_section()
                grid, hdr_rows = expand_table_grid(child)
                if grid and len(grid[0]) >= 1:
                    headers, data_rows = build_headers(grid, hdr_rows)
                    if _is_nav_table(child, headers, data_rows):
                        continue
                    cap_title, meta, footnotes = extract_table_context(child)
                    nonlocal pending_date_prefix
                    if pending_date_prefix:
                        meta = f"{pending_date_prefix} | {meta}" if meta else pending_date_prefix
                        pending_date_prefix = ""
                    tbl_cls = " ".join(child.get("class") or [])
                    if "infobox" in tbl_cls.lower():
                        base_t = cap_title or title or current_title
                        tbl_title = f"Infobox: {base_t}" if not base_t.lower().startswith("infobox") else base_t
                        # Append up to 10 key bridge-entity links from Infobox so multi-hop agents can jump cleanly
                        if is_wikipedia:
                            ib_links: list[str] = []
                            seen_ib: set[str] = set()
                            for a_ib in child.find_all("a", href=True):
                                ltxt = " ".join(a_ib.get_text(" ", strip=True).split())
                                if len(ltxt) < 3 or ltxt.isdigit():
                                    continue
                                aurl = urljoin(url, str(a_ib["href"]).strip())
                                ap = urlparse(aurl)
                                if (
                                    ap.scheme in {"http", "https"}
                                    and "en.wikipedia.org" in (ap.hostname or "").lower()
                                    and ap.path.startswith("/wiki/")
                                    and not _WIKI_SKIP_NS_RE.search(ap.path)
                                    and aurl not in seen_ib
                                ):
                                    seen_ib.add(aurl)
                                    ib_links.append(f"[{ltxt}]({aurl})")
                                    if len(ib_links) >= 10:
                                        break
                            if ib_links:
                                footnotes = (footnotes + " | " if footnotes else "") + "Related links: " + ", ".join(ib_links)
                    elif cap_title:
                        tbl_title = cap_title
                    elif (current_title or "").strip().lower() in _GENERIC_TITLES or current_title == url:
                        first_hdr = next((h.strip() for h in headers if h.strip() and not h.strip().lower().startswith("col ")), "")
                        tbl_title = first_hdr[:140] if first_hdr else f"{current_title} (Table)"
                    else:
                        tbl_title = f"{current_title} (Table)"
                    content = format_table_markdown(headers, data_rows, meta=meta, footnotes=footnotes)
                    tbl_date = parse_iso_date(f"{cap_title} {meta} {' '.join(headers)}") or doc_date
                    fin_meta = extract_financial_metadata(headers, data_rows, meta=meta, footnotes=footnotes)
                    fn_list = [f.strip() for f in footnotes.split(" | ") if f.strip()] if footnotes else []
                    blocks.append(
                        ExtractedBlock(
                            kind="table",
                            title=tbl_title,
                            heading_path=current_heading_path,
                            content=content,
                            doc_date=tbl_date,
                            table_rows=data_rows,
                            table_header=headers,
                            table_meta=" | ".join(p for p in [meta, footnotes] if p),
                            provenance={"url": url, "heading_path": current_heading_path, "kind": "table"},
                            level=current_level,
                            footnotes=fn_list,
                            units=fin_meta["units"],
                            currency=fin_meta["currency"],
                            periods=fin_meta["periods"],
                            is_restated=fin_meta["is_restated"],
                        )
                    )
                continue
            if name == "figure":
                _flush_section()
                figcap = child.find("figcaption")
                cap_txt = " ".join(figcap.get_text(" ", strip=True).split()) if figcap else ""
                svg = child.find("svg")
                tbl = child.find("table")
                img = child.find("img")
                if tbl is not None:
                    _walk(child)
                    continue
                if svg is not None:
                    svg_txt, c_data = _extract_svg_chart_data(svg)
                    body = "\n".join(p for p in [cap_txt, svg_txt] if p).strip()
                    if body:
                        blocks.append(
                            ExtractedBlock(
                                kind="chart",
                                title=cap_txt or f"{current_title} (Chart)",
                                heading_path=current_heading_path,
                                content=body,
                                doc_date=doc_date,
                                provenance={"url": url, "heading_path": current_heading_path, "kind": "chart"},
                                level=current_level,
                                units=c_data.get("units", ""),
                                chart_data=c_data,
                            )
                        )
                    continue
                if img is not None:
                    alt = (img.get("alt") or "").strip()
                    data_desc = (img.get("data-description") or img.get("aria-label") or "").strip()
                    if re.search(r"\b(chart|graph|plot|figure|diagram|trend)\b", f"{cap_txt} {alt} {data_desc}", re.I):
                        c_warn = [make_warning("partial", "Image-only chart detected; numeric points cannot be extracted without structured data.")]
                        body = "\n".join(p for p in [cap_txt, f"Alt text: {alt}" if alt else "", data_desc] if p).strip() or "Image-only chart (no structured data available)."
                        blocks.append(
                            ExtractedBlock(
                                kind="chart",
                                title=cap_txt or alt or f"{current_title} (Chart)",
                                heading_path=current_heading_path,
                                content=body,
                                doc_date=doc_date,
                                warnings=c_warn,
                                provenance={"url": url, "heading_path": current_heading_path, "kind": "chart"},
                            )
                        )
                        continue
                if cap_txt:
                    current_parts.append(cap_txt)
                continue
            if name == "svg":
                svg_txt, c_data = _extract_svg_chart_data(child)
                if svg_txt and len(svg_txt) > 30:
                    _flush_section()
                    blocks.append(
                        ExtractedBlock(
                            kind="chart",
                            title=f"{current_title} (Chart)",
                            heading_path=current_heading_path,
                            content=svg_txt,
                            doc_date=doc_date,
                            provenance={"url": url, "heading_path": current_heading_path, "kind": "chart"},
                            level=current_level,
                            units=c_data.get("units", ""),
                            chart_data=c_data,
                        )
                    )
                continue
            if name in {"pre", "code"} and name == "pre":
                code_txt = child.get_text("\n", strip=False).strip()
                if code_txt:
                    current_parts.append(f"```\n{code_txt}\n```")
                continue
            if name == "blockquote":
                btxt = _render_inline_with_links(child, url)
                if btxt:
                    current_parts.append(f"> {btxt}")
                current_links.extend(_extract_links(child, url))
                continue
            if name in {"ul", "ol"}:
                for li in child.find_all("li", recursive=False):
                    ltxt = _render_inline_with_links(li, url)
                    if ltxt:
                        current_parts.append(f"- {ltxt}")
                    current_links.extend(_extract_links(li, url))
                continue
            if name == "p":
                keep_bridge = is_wikipedia and len(blocks) <= 2
                ptxt = _render_inline_with_links(child, url, preserve_wiki_bridge_links=keep_bridge)
                if ptxt:
                    current_parts.append(ptxt)
                current_links.extend(_extract_links(child, url))
                continue
            if name == "dl":
                for sub in child.find_all(["dt", "dd"], recursive=False):
                    stxt = " ".join(sub.get_text(" ", strip=True).split())
                    if stxt:
                        prefix = "**" if sub.name == "dt" else "  "
                        suffix = "**" if sub.name == "dt" else ""
                        current_parts.append(f"{prefix}{stxt}{suffix}")
                continue
            # Container element — recurse
            _walk(child)

    _walk(root)
    _flush_section()

    # Fallback: if structured walk produced nothing, try plain text / trafilatura
    if not blocks:
        plain = normalize_whitespace(root.get_text("\n"))
        if plain:
            blocks.append(
                ExtractedBlock(
                    kind="section",
                    title=title or "Content",
                    heading_path=title or "Content",
                    content=plain,
                    doc_date=doc_date,
                    provenance={"url": url, "heading_path": title or "Content", "kind": "section"},
                )
            )

    full_text = "\n\n".join(b.content for b in blocks if b.content)
    return ExtractedDocument(
        url=url,
        title=title or url,
        doc_date=doc_date,
        blocks=blocks,
        full_text=full_text,
        warnings=warnings,
    )
