"""Structure-preserving HTML & chart extractor with injection quarantine."""

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from app.contract import WarningItem, make_warning
from app.extract.normalize import extract_document_date, normalize_whitespace, parse_iso_date
from app.extract.structure import ExtractedBlock, ExtractedDocument
from app.extract.tables import build_headers, expand_table_grid, extract_table_context, format_table_markdown
from app.safety.injection import scan_and_clean_html

_CHROME_TAGS = {"nav", "header", "footer", "aside", "form"}
_CHROME_CLASS_RE = re.compile(
    r"\b(cookie[-_]?banner|cookie[-_]?consent|gdpr|nav[-_]?bar|navbar|sidebar|breadcrumb|social[-_]?share|ad[-_]?slot|advertisement|newsletter[-_]?signup)\b",
    re.I,
)
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


def _is_chrome(tag: Tag) -> bool:
    if not isinstance(tag, Tag):
        return False
    if tag.name in _CHROME_TAGS:
        # Preserve <header> if it contains the sole <h1>
        if tag.name == "header" and tag.find("h1"):
            return False
        # Preserve <form> if inside search/main? No, nav/cookie forms are chrome
        return True
    role = str(tag.get("role") or "").lower()
    if role in {"navigation", "banner", "contentinfo", "complementary", "dialog"}:
        return True
    cls = " ".join(tag.get("class") or [])
    tid = str(tag.get("id") or "")
    if _CHROME_CLASS_RE.search(f"{cls} {tid}"):
        # Guard against accidentally removing main content wrapper
        if tag.name in {"main", "article", "body", "html"}:
            return False
        if tag.find("table") or len(tag.get_text(" ", strip=True)) > 2500:
            return False
        return True
    return False


def _extract_svg_chart_text(el: Tag) -> str:
    parts: list[str] = []
    title_el = el.find("title")
    if title_el and title_el.get_text(strip=True):
        parts.append(f"Chart title: {title_el.get_text(' ', strip=True)}")
    desc_el = el.find("desc")
    if desc_el and desc_el.get_text(strip=True):
        parts.append(f"Description: {desc_el.get_text(' ', strip=True)}")
    texts = [t.get_text(" ", strip=True) for t in el.find_all("text") if t.get_text(" ", strip=True)]
    if texts:
        # Preserve order, deduplicate consecutive repeats
        deduped: list[str] = []
        for t in texts:
            if not deduped or deduped[-1] != t:
                deduped.append(t)
        parts.append("Labels/Values: " + " | ".join(deduped[:120]))
    return "\n".join(parts)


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

    # Prefer <main> or <article> when substantive, else <body>
    root: Tag = soup.body or soup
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

    def _flush_section() -> None:
        nonlocal current_parts, current_links
        text = normalize_whitespace("\n".join(current_parts))
        if text:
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
                )
            )
        current_parts = []
        current_links = []

    def _update_heading(tag: Tag) -> None:
        nonlocal current_heading_path, current_title
        level = int(tag.name[1])
        htxt = " ".join(tag.get_text(" ", strip=True).split())
        if not htxt:
            return
        while heading_stack and heading_stack[-1][0] >= level:
            heading_stack.pop()
        heading_stack.append((level, htxt))
        current_title = htxt
        current_heading_path = " > ".join(h for _, h in heading_stack)

    def _walk(node: Tag) -> None:
        for child in node.children:
            if not isinstance(child, Tag):
                txt = str(child).strip()
                if txt and len(txt) > 1:
                    current_parts.append(txt)
                continue
            name = child.name.lower()
            if name in _HEADING_TAGS:
                _flush_section()
                _update_heading(child)
                continue
            if name == "table":
                _flush_section()
                grid, hdr_rows = expand_table_grid(child)
                if grid and len(grid[0]) >= 1:
                    headers, data_rows = build_headers(grid, hdr_rows)
                    cap_title, meta, footnotes = extract_table_context(child)
                    tbl_title = cap_title or f"{current_title} (Table)"
                    content = format_table_markdown(headers, data_rows, meta=meta, footnotes=footnotes)
                    tbl_date = parse_iso_date(f"{cap_title} {meta} {' '.join(headers)}") or doc_date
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
                    svg_txt = _extract_svg_chart_text(svg)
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
                svg_txt = _extract_svg_chart_text(child)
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
                        )
                    )
                continue
            if name in {"pre", "code"} and name == "pre":
                code_txt = child.get_text("\n", strip=False).strip()
                if code_txt:
                    current_parts.append(f"```\n{code_txt}\n```")
                continue
            if name == "blockquote":
                btxt = " ".join(child.get_text(" ", strip=True).split())
                if btxt:
                    current_parts.append(f"> {btxt}")
                current_links.extend(_extract_links(child, url))
                continue
            if name in {"ul", "ol"}:
                for li in child.find_all("li", recursive=False):
                    ltxt = " ".join(li.get_text(" ", strip=True).split())
                    if ltxt:
                        current_parts.append(f"- {ltxt}")
                    current_links.extend(_extract_links(li, url))
                continue
            if name == "p":
                ptxt = " ".join(child.get_text(" ", strip=True).split())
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
