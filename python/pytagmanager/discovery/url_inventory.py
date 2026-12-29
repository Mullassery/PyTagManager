"""What MudFish's crawl found that the sitemap does not list.

A tag audit usually starts from the sitemap, so pages missing from it are
never audited: campaign landing pages, old checkout flows, and whole
subdomains (`checkout.`, `shop.`, `blog.`, `m.`) that may run another GTM
container, an older one, or none. MudFish follows the links themselves;
comparing what it reached with the sitemap shows what the sitemap leaves out.

Findings (stage `urls`):

* `urls.subdomain_discovered` (medium): a subdomain of the site that pages
  link to, and the sitemap does not list. Its tagging is not covered.
* `urls.not_in_sitemap` (low): pages reached by links that the sitemap does
  not list (one finding, the pages in its evidence).
* `urls.sitemap_missing` (low): no sitemap was found.
* `urls.sitemap_not_linked` (info): sitemap pages no crawled page links to
  (reported only when the crawl was not cut short by its page cap).

Only the sitemap files are fetched (robots.txt `Sitemap:` lines, then
`/sitemap.xml`), with a page and size cap.
"""

from __future__ import annotations

import gzip
import re
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import urljoin, urlsplit

_LOC = re.compile(rb"<loc>\s*([^<\s]+)\s*</loc>", re.IGNORECASE)
_MAX_BYTES = 20 * 1024 * 1024
_SKIP_EXT = re.compile(
    r"\.(png|jpe?g|gif|svg|webp|ico|pdf|zip|css|js|xml|json|mp4|mp3|woff2?)$", re.IGNORECASE
)


def registrable_domain(host: str) -> str:
    """Last two labels, or three for common two-part suffixes (co.uk, com.au, ...)."""
    parts = host.lower().strip(".").split(".")
    if (
        len(parts) >= 3
        and parts[-2] in ("co", "com", "org", "net", "gov", "ac", "edu")
        and len(parts[-1]) == 2
    ):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def normalize(url: str) -> str:
    s = urlsplit(url)
    path = s.path.rstrip("/") or "/"
    return f"{s.scheme.lower()}://{(s.hostname or '').lower()}{path}" + (
        f"?{s.query}" if s.query else ""
    )


def _get(url: str, timeout: float) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": "pytagmanager-audit"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (http/https only, checked below)
            if resp.status != 200:
                return None
            data = resp.read(_MAX_BYTES + 1)[:_MAX_BYTES]
    except Exception:
        return None
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except OSError:
            return None
    return data


def sitemap_urls(
    start_url: str, *, max_sitemaps: int = 20, timeout: float = 15.0
) -> tuple[list[str], list[str]]:
    """(page URLs, sitemap files read). Follows sitemap indexes."""
    origin = urlsplit(start_url)
    if origin.scheme not in ("http", "https"):
        raise ValueError("start_url must be http(s)")
    base = f"{origin.scheme}://{origin.netloc}/"
    queue: list[str] = []
    robots = _get(urljoin(base, "robots.txt"), timeout)
    if robots:
        for line in robots.decode("utf-8", "replace").splitlines():
            if line.lower().startswith("sitemap:"):
                queue.append(line.split(":", 1)[1].strip())
    if not queue:
        queue.append(urljoin(base, "sitemap.xml"))
    pages: list[str] = []
    read: list[str] = []
    seen: set[str] = set()
    while queue and len(read) < max_sitemaps:
        sm = queue.pop(0)
        if sm in seen or urlsplit(sm).scheme not in ("http", "https"):
            continue
        seen.add(sm)
        data = _get(sm, timeout)
        if not data:
            continue
        read.append(sm)
        locs = [m.decode("utf-8", "replace") for m in _LOC.findall(data)]
        if b"<sitemapindex" in data[:2000].lower():
            queue.extend(locs)
        else:
            pages.extend(locs)
    return pages, read


def links_from_pages(pages: Iterable[Any]) -> dict[str, set[str]]:
    """{linked URL: pages linking to it} from MudFish crawl pages (their
    semantic graph's anchors)."""
    links: dict[str, set[str]] = {}
    for page in pages:
        graph = getattr(page, "graph", None)
        for node in getattr(graph, "nodes", []) or []:
            if node.tag != "a":
                continue
            href = (node.attributes or {}).get("href", "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            target = urljoin(page.url, href)
            if urlsplit(target).scheme in ("http", "https") and not _SKIP_EXT.search(
                urlsplit(target).path
            ):
                links.setdefault(target.split("#", 1)[0], set()).add(page.url)
    return links


def inventory(
    start_url: str,
    crawled: Sequence[str],
    links: Mapping[str, set[str]],
    sitemap: Sequence[str] | None,
    *,
    crawl_capped: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(summary, findings) comparing what the crawl reached and linked to
    with the sitemap (`None`: no sitemap found)."""
    findings: list[dict[str, Any]] = []
    host = (urlsplit(start_url).hostname or "").lower()
    site = registrable_domain(host)

    def add(rule, severity, message, fix, evidence, url=None):
        findings.append(
            {
                "stage": "urls",
                "rule": rule,
                "severity": severity,
                "url": url or start_url,
                "tag_id": None,
                "message": message,
                "fix": fix,
                "evidence": evidence,
            }
        )

    in_sitemap = {normalize(u) for u in sitemap or ()}
    sitemap_hosts = {(urlsplit(u).hostname or "").lower() for u in sitemap or ()}

    subdomains: dict[str, set[str]] = {}
    for target, sources in links.items():
        h = (urlsplit(target).hostname or "").lower()
        if (
            h
            and h != host
            and h != f"www.{host}"
            and f"www.{h}" != host
            and registrable_domain(h) == site
        ):
            subdomains.setdefault(h, set()).update(sources)
    unknown = {h: s for h, s in subdomains.items() if h not in sitemap_hosts}
    for h, sources in sorted(unknown.items()):
        add(
            "urls.subdomain_discovered",
            "medium",
            f"Pages link to {h}, which the sitemap does not list; its tagging is outside this audit.",
            f"Audit {h} too: check it loads the same GTM container and that cross-domain measurement "
            "(GA4 linker) covers the hop.",
            {"subdomain": h, "linked_from": sorted(sources)[:10]},
        )

    not_listed: list[str] = []
    if sitemap is None:
        add(
            "urls.sitemap_missing",
            "low",
            "No sitemap was found (robots.txt Sitemap: or /sitemap.xml).",
            "Publish a sitemap so audits and search engines know every page.",
            {},
        )
    else:
        not_listed = sorted(u for u in crawled if normalize(u) not in in_sitemap)
        if not_listed:
            add(
                "urls.not_in_sitemap",
                "low",
                f"{len(not_listed)} page(s) reached through links are not in the sitemap; an audit that starts "
                "from the sitemap never sees them.",
                "Add them to the sitemap, or remove them if they should no longer exist.",
                {"pages": not_listed[:50], "count": len(not_listed)},
            )
        if not crawl_capped:
            linked = {normalize(u) for u in links} | {normalize(u) for u in crawled}
            orphans = sorted(
                u
                for u in sitemap
                if normalize(u) not in linked and (urlsplit(u).hostname or "").lower() == host
            )
            if orphans:
                add(
                    "urls.sitemap_not_linked",
                    "info",
                    f"{len(orphans)} sitemap page(s) are not linked from any crawled page.",
                    "Link them, or drop them from the sitemap if they are retired.",
                    {"pages": orphans[:50], "count": len(orphans)},
                )

    summary = {
        "sitemap_urls": len(sitemap) if sitemap is not None else None,
        "not_in_sitemap": len(not_listed),
        "subdomains_linked": sorted(subdomains),
    }
    return summary, findings
