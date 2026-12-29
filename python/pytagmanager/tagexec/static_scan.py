"""Static code intelligence (docs/VISION.md §17, Phase 1.85 item 1):
detect GTM container snippets and hard-coded vendor tracking
implementations from a page's HTML.

**Scans rendered HTML, not the raw server response.** `ObservationSession.
capture_html()` (a thin wrapper over Playwright's `page.content()`) is the
intended source: a GTM container's loader script inserts a real
`<script src="...gtm.js?id=...">` tag into the live DOM, so scanning the
*rendered* page catches both a container present in the original HTML
source and one injected later by JS -- the raw pre-render source can only
ever show the former. The tradeoff: from a single snapshot, this module
cannot tell *which* case it was. `detect_delayed_containers()` below
covers that by comparing two snapshots (e.g. "page_load" vs. after a
consent-accept interaction) instead of guessing from static source
context, which is why this module -- deliberately -- does not attempt to
regex-guess "is this GTM load wrapped in a consent/click/DOM-ready gate"
from source structure alone; that would be a confidence-free guess dressed
up as analysis.

What counts as a vendor comes from the provider registry
(`pytagmanager.providers`), which every other scanner uses too. A vendor
absent from it is simply not detected -- never silently reported as "not
present."

**Matches structurally, not by raw substring.** `_TagSourceExtractor`
(a stdlib `html.parser.HTMLParser`) extracts real `<script src>`/
`<iframe src>` attribute values and real inline `<script>` bodies; GTM
container detection matches only against the former (a container ID is
only "loaded" if an actual element with that src exists in the DOM right
now), while vendor detection also checks inline script text (a vendor
init call is real static evidence wherever it appears in a page's own
script source, even inside a conditionally-executed handler). Regexing
the raw HTML dump as one blob was tried first and rejected: it
false-positived on a container ID that appeared only as a string literal
inside an unrelated (not-yet-fired) event handler's source code, not an
element actually present in the DOM.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from html.parser import HTMLParser

from pytagmanager.providers import ProviderMatch, registry
from pytagmanager.providers.google import GTM, GTM_NOSCRIPT

# A script line that is only a comment: code that does not run.
_COMMENT_LINE = re.compile(r"^[ \t]*(?://.*|/\*(?:(?!\*/).)*\*/[ \t]*)$", re.MULTILINE)


class _TagSourceExtractor(HTMLParser):
    """Extracts only what's actually structurally present -- `src`
    attribute values of real `<script>`/`<iframe>` elements, and the text
    content of inline (no-`src`) `<script>` elements -- instead of
    substring-matching the raw HTML dump. Matching against raw text would
    false-positive on a URL/ID that merely appears as a string literal
    inside some *other* script's source (e.g. a consent-gated loader whose
    handler body contains the container ID it will inject *if* clicked,
    which is not the same as the container actually being loaded now)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.script_srcs: list[str] = []
        self.iframe_srcs: list[str] = []
        self.inline_script_texts: list[str] = []
        self._in_inline_script = False
        self._current_inline_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        if tag == "script":
            src = attrs_dict.get("src")
            if src:
                self.script_srcs.append(src)
                self._in_inline_script = False
            else:
                self._in_inline_script = True
                self._current_inline_chunks = []
        elif tag == "iframe":
            src = attrs_dict.get("src")
            if src:
                self.iframe_srcs.append(src)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_inline_script:
            self.inline_script_texts.append("".join(self._current_inline_chunks))
            self._in_inline_script = False
            self._current_inline_chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_inline_script:
            self._current_inline_chunks.append(data)


def _extract(html: str) -> _TagSourceExtractor:
    parser = _TagSourceExtractor()
    parser.feed(html)
    return parser


@dataclass(frozen=True)
class GtmContainerDetection:
    container_id: str
    load_mechanism: str  # "script_tag" | "noscript_iframe" | "network_request"


@dataclass(frozen=True)
class VendorDetection:
    vendor: str
    category: str
    evidence: str  # matched snippet, length-capped -- not raw page content
    account_id: str | None = None  # pixel, property, site or container id
    confidence: str = "high"  # high | medium | low
    rule_version: str = "1"

    @property
    def identity_key(self) -> tuple[str, str]:
        """(vendor, evidence) rather than just vendor -- the same vendor
        can legitimately appear more than once with different container/
        pixel IDs (e.g. two GA4 measurement IDs), which is itself a
        duplicate-implementation signal `tagexec/duplicates.py` consumes,
        not noise to collapse away."""
        return (self.vendor, self.evidence)


@dataclass(frozen=True)
class StaticScanResult:
    page_url: str
    gtm_containers: tuple[GtmContainerDetection, ...]
    vendors: tuple[VendorDetection, ...]
    # Providers seen in the page's network traffic (`with_network()`)
    network: tuple[ProviderMatch, ...] = ()

    @property
    def gtm_container_ids(self) -> tuple[str, ...]:
        return tuple(sorted({c.container_id for c in self.gtm_containers}))

    @property
    def has_multiple_gtm_containers(self) -> bool:
        return len(self.gtm_container_ids) > 1


def _detect_gtm_containers(
    extractor: _TagSourceExtractor,
) -> tuple[GtmContainerDetection, ...]:
    # Only real script/iframe `src` attribute values -- never inline script
    # text -- so a container ID that merely appears as a string literal
    # inside some *other* (e.g. not-yet-fired event handler) script isn't
    # mistaken for a container that's actually loaded right now. Note:
    # when `html` came from Playwright's rendered `page.content()`, a
    # `<noscript>` element's children are never part of the live DOM in a
    # JS-enabled browser (browsers don't parse noscript content when
    # scripting is enabled) -- the noscript_iframe path only fires when
    # `scan_html()` is given pre-render/raw source HTML instead.
    seen: dict = {}
    for src in extractor.script_srcs:
        match = GTM.scripts[0].in_url(src)
        if match:
            seen.setdefault(match["id"], "script_tag")
    for src in extractor.iframe_srcs:
        match = GTM_NOSCRIPT.in_url(src)
        if match:
            seen.setdefault(match["id"], "noscript_iframe")
    return tuple(
        GtmContainerDetection(container_id=container_id, load_mechanism=mechanism)
        for container_id, mechanism in sorted(seen.items())
    )


def _detect_vendors(extractor: _TagSourceExtractor) -> tuple[VendorDetection, ...]:
    # Checked against both real src attribute values and inline script
    # bodies: unlike GTM container detection (which is about "is this
    # actively loaded right now"), a vendor SDK init call appearing
    # anywhere in a page's own script source -- even inside a
    # conditionally-executed handler -- is still real "hard-coded vendor
    # implementation" evidence per docs/VISION.md §17, not a false
    # positive to filter out.
    detections = [
        VendorDetection(
            vendor=found.provider.name,
            category=found.provider.category,
            evidence=found.evidence,
            account_id=found.account_id,
            confidence=found.confidence,
            rule_version=found.provider.version,
        )
        for found in registry.match_page(
            [*extractor.script_srcs, *extractor.iframe_srcs],
            [_COMMENT_LINE.sub("", text) for text in extractor.inline_script_texts],
        )
        if found.provider.id != GTM.id  # reported as containers
    ]
    # Dedupe identical (vendor, evidence) pairs -- the same script tag can
    # be matched by more than one signature pass in rare cases, and a
    # vendor script referenced twice in markup is not two findings.
    unique = {d.identity_key: d for d in detections}
    return tuple(sorted(unique.values(), key=lambda d: (d.vendor, d.evidence)))


def scan_html(html: str, page_url: str) -> StaticScanResult:
    """Single-snapshot scan: every GTM container and vendor SDK reference
    findable in `html` right now. Call again on a later snapshot (e.g.
    after a consent interaction) and compare with
    `detect_delayed_containers()`/`detect_delayed_vendors()` to find
    implementations that weren't present yet at this snapshot."""
    extractor = _extract(html)
    return StaticScanResult(
        page_url=page_url,
        gtm_containers=_detect_gtm_containers(extractor),
        vendors=_detect_vendors(extractor),
    )


def with_network(result: StaticScanResult, matches: Sequence[ProviderMatch]) -> StaticScanResult:
    """`result` plus what the page's traffic showed: vendors that a bundle,
    an iframe or a tag manager fired without leaving a snippet in the DOM,
    and GTM containers loaded inside iframes."""
    loaded = {i for m in matches if m.provider.id == GTM.id for i in m.account_ids}
    containers = [
        *result.gtm_containers,
        *(
            GtmContainerDetection(i, "network_request")
            for i in loaded - set(result.gtm_container_ids)
        ),
    ]
    return replace(
        result,
        gtm_containers=tuple(sorted(containers, key=lambda c: c.container_id)),
        network=tuple(m for m in matches if m.provider.id != GTM.id),
    )


def classify_vendor_url(url: str) -> tuple[str, str] | None:
    """(vendor, category) of one URL (a script `src` or a request), or None
    when no registered provider matches. GTM's own loader is reported as a
    container, not a vendor."""
    for match in registry.match(url):
        if match.provider.id != GTM.id:
            return (match.provider.name, match.provider.category)
    return None


def detect_delayed_containers(
    baseline: StaticScanResult, later: StaticScanResult
) -> tuple[str, ...]:
    """GTM container IDs present in `later` but absent from `baseline` --
    evidence the container loaded sometime between the two snapshots
    (consent-gated, interaction-gated, or just slow), not present at the
    baseline's point in time. Order-independent identity (container ID),
    not `GtmContainerDetection` equality, since the same container can
    legitimately change `load_mechanism` between snapshots."""
    baseline_ids = set(baseline.gtm_container_ids)
    return tuple(cid for cid in later.gtm_container_ids if cid not in baseline_ids)


def detect_delayed_vendors(
    baseline: StaticScanResult, later: StaticScanResult
) -> tuple[VendorDetection, ...]:
    baseline_keys = {v.identity_key for v in baseline.vendors}
    return tuple(v for v in later.vendors if v.identity_key not in baseline_keys)
