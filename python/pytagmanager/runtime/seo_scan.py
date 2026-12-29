"""SEO from the pages the audit already rendered (no extra requests).

Content parsing is QuillSift's (`quillsift.parse_html`, deterministic, no
model call): it separates the main content from navigation, sidebars and
banners, and reads the page metadata. That is what the content checks need:
thin pages, the same content on several URLs, images without alt text in
the content itself. Without QuillSift only the head-level checks run (title,
description, h1, canonical, noindex, lang), and the stage says so.

Findings use the `site_audit` shape with stage `seo`; at the same severity
they rank after security and tagging findings.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Mapping, Sequence
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit


class _Head(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self.description: str | None = None
        self.canonical: str | None = None
        self.robots = ""
        self.lang = ""
        self.h1 = 0
        self.images = 0
        self.images_without_alt = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            name = a.get("name", "").lower()
            if name == "description":
                self.description = a.get("content", "").strip()
            elif name == "robots":
                self.robots = a.get("content", "").lower()
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical = a.get("href", "").strip()
        elif tag == "h1":
            self.h1 += 1
        elif tag == "img":
            self.images += 1
            if "alt" not in a:
                self.images_without_alt += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


def quillsift_parser() -> Any | None:
    """`quillsift.parse_html`, or None when QuillSift is not installed."""
    try:
        import quillsift
    except ImportError:
        return None
    return getattr(quillsift, "parse_html", None)


_WORD = re.compile(r"\w+", re.UNICODE)
_IMG_NO_ALT = re.compile(r"!\[\]\(")


def content_facts(url: str, html: str, parse_html: Any) -> dict[str, Any]:
    """Main-content facts from QuillSift's parse."""
    parsed = parse_html(html, base_url=url, format="json", content="main")
    words = _WORD.findall(parsed.get("text") or "")
    markdown = parsed.get("markdown") or ""
    return {
        "metadata": parsed.get("metadata") or {},
        "words": len(words),
        "shingles": {" ".join(words[i : i + 5]).lower() for i in range(max(0, len(words) - 4))},
        "content_images": len(parsed.get("images") or []),
        "content_images_without_alt": len(_IMG_NO_ALT.findall(markdown)),
    }


def page_facts(url: str, html: str, parse_html: Any = None) -> dict[str, Any]:
    p = _Head()
    with contextlib.suppress(Exception):  # malformed HTML: keep what was parsed
        p.feed(html or "")
    content = content_facts(url, html, parse_html) if parse_html else None
    return {
        "content": content,
        "url": url,
        "title": " ".join(p.title.split()),
        "description": p.description,
        "canonical": urljoin(url, p.canonical) if p.canonical else None,
        "noindex": "noindex" in p.robots,
        "lang": p.lang,
        "h1": p.h1,
        "images": p.images,
        "images_without_alt": p.images_without_alt,
    }


def _norm(url: str) -> str:
    s = urlsplit(url)
    return f"{s.scheme}://{s.netloc.lower()}{s.path.rstrip('/') or '/'}"


def scan(
    pages: Sequence[Mapping[str, str]],
    *,
    broken_links: Sequence[Mapping[str, Any]] = (),
    parse_html: Any = "auto",
    thin_words: int = 150,
) -> list[dict[str, Any]]:
    """Findings for `pages` (`{"url", "html"}`), plus `broken_links`
    (`{"url", "status"}` from the crawl). `parse_html`: QuillSift's parser
    (`"auto"`: use it when installed; None: head-level checks only)."""
    if parse_html == "auto":
        parse_html = quillsift_parser()
    findings: list[dict[str, Any]] = []

    def add(
        rule: str,
        severity: str,
        url: str | None,
        message: str,
        fix: str,
        evidence: Mapping[str, Any] | None = None,
    ):
        findings.append(
            {
                "stage": "seo",
                "rule": rule,
                "severity": severity,
                "url": url,
                "tag_id": None,
                "message": message,
                "fix": fix,
                "evidence": dict(evidence or {}),
            }
        )

    facts = []
    for p in pages:
        if not p.get("html"):
            continue
        try:
            facts.append(page_facts(p["url"], p["html"], parse_html))
        except Exception as exc:  # QuillSift could not parse this page
            facts.append(page_facts(p["url"], p["html"], None))
            add(
                "seo.content_unparsed",
                "info",
                p["url"],
                f"QuillSift could not parse the page: {exc}",
                "Check the page's HTML.",
            )
    for f in facts:
        url = f["url"]
        if not f["title"]:
            add(
                "seo.missing_title",
                "medium",
                url,
                "The page has no <title>.",
                "Give every page a unique, descriptive title.",
            )
        elif len(f["title"]) > 65:
            add(
                "seo.long_title",
                "info",
                url,
                f"The title is {len(f['title'])} characters; search results cut it near 60.",
                "Shorten it to about 60 characters.",
                {"title": f["title"]},
            )
        if not f["description"]:
            add(
                "seo.missing_description",
                "low",
                url,
                "The page has no meta description.",
                "Add a meta description of about 150 characters.",
            )
        if f["h1"] == 0:
            add(
                "seo.missing_h1",
                "low",
                url,
                "The page has no <h1>.",
                "Give the page one <h1> describing its content.",
            )
        elif f["h1"] > 1:
            add(
                "seo.multiple_h1",
                "info",
                url,
                f"The page has {f['h1']} <h1> elements.",
                "Keep one <h1> per page.",
                {"count": f["h1"]},
            )
        if f["noindex"]:
            add(
                "seo.noindex",
                "medium",
                url,
                "The page tells search engines not to index it (robots noindex).",
                "Remove noindex unless the page should stay out of search.",
            )
        if not f["canonical"]:
            add(
                "seo.missing_canonical",
                "low",
                url,
                "The page has no canonical link.",
                'Add <link rel="canonical"> pointing at the page\'s preferred URL.',
            )
        elif _norm(f["canonical"]) != _norm(url):
            add(
                "seo.canonical_elsewhere",
                "info",
                url,
                f"The canonical points at {f['canonical']}.",
                "Expected for variants (parameters, duplicates); otherwise point it at the page itself.",
                {"canonical": f["canonical"]},
            )
        if not f["lang"]:
            add(
                "seo.missing_lang",
                "low",
                url,
                "<html> has no lang attribute.",
                'Set lang (e.g. <html lang="en">).',
            )
        c = f["content"]
        if c is not None:
            if c["words"] < thin_words:
                add(
                    "seo.thin_content",
                    "low",
                    url,
                    f"The main content has {c['words']} words (navigation and banners excluded).",
                    "Pages meant to rank need substantive content; otherwise consider noindex.",
                    {"words": c["words"]},
                )
            if c["content_images_without_alt"]:
                add(
                    "seo.images_without_alt",
                    "low",
                    url,
                    f"{c['content_images_without_alt']} of {c['content_images']} image(s) in the main content "
                    "have no alt text.",
                    'Add alt text (empty alt="" for decorative images).',
                    {"count": c["content_images_without_alt"]},
                )
        elif f["images_without_alt"]:
            add(
                "seo.images_without_alt",
                "low",
                url,
                f"{f['images_without_alt']} of {f['images']} image(s) have no alt attribute.",
                'Add alt text (empty alt="" for decorative images).',
                {"count": f["images_without_alt"]},
            )

    for field, rule in (
        ("title", "seo.duplicate_title"),
        ("description", "seo.duplicate_description"),
    ):
        groups: dict[str, list[str]] = {}
        for f in facts:
            if f[field]:
                groups.setdefault(f[field], []).append(f["url"])
        for value, urls in groups.items():
            if len(urls) > 1:
                add(
                    rule,
                    "low",
                    urls[0],
                    f"{len(urls)} pages share the same {field}: {value[:80]!r}.",
                    f"Give each page its own {field}.",
                    {"pages": urls},
                )

    # The same main content on several URLs (QuillSift's content parse).
    with_content = [f for f in facts if f["content"] and len(f["content"]["shingles"]) >= 20]
    grouped: set[str] = set()
    for i, a in enumerate(with_content):
        if a["url"] in grouped:
            continue
        same = [a["url"]]
        for b in with_content[i + 1 :]:
            sa, sb = a["content"]["shingles"], b["content"]["shingles"]
            if b["url"] not in grouped and len(sa & sb) / len(sa | sb) >= 0.9:
                same.append(b["url"])
        if len(same) > 1:
            grouped.update(same)
            add(
                "seo.duplicate_content",
                "medium",
                same[0],
                f"{len(same)} URLs have (nearly) the same main content.",
                "Point their canonical at one URL, or redirect the others.",
                {"pages": same},
            )

    for link in broken_links:
        add(
            "seo.broken_link",
            "medium",
            link["url"],
            f"A linked page returns {link['status']}.",
            "Fix or remove links to it, or redirect it.",
            {"status": link["status"]},
        )
    return findings
