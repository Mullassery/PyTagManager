"""The provider interface: everything PyTagManager knows about one marketing
or analytics technology, in one place.

A provider answers four questions about a request: is it mine (`match`),
what does it say (`parse`), which account is it for (`identify`) and what
kind of event is it (`classify`). Most providers only fill in the fields
below; one with an unusual wire format overrides the methods.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from pytagmanager.providers.request import TrackingRequest

HIGH, MEDIUM, LOW = "high", "medium", "low"
CONFIDENCE_LEVELS = (HIGH, MEDIUM, LOW)

SCRIPT, BEACON = "script", "beacon"

PAGE_VIEW, INTERACTION, IDENTITY, UNKNOWN = "page_view", "interaction", "identity", "unknown"
_PAGE_VIEW_NAMES = frozenset(
    {
        "pageview",
        "pageviews",
        "page",
        "pageload",
        "pagevisit",
        "pagedisplay",
        "viewpage",
        "visitwebpage",
        "trackpageview",
        "webwebpagedetailspageviews",
    }
)

_EVIDENCE_MAX = 200
# How far into a query string a script's account id is looked for.
_QUERY_MAX = 2000


@dataclass(frozen=True)
class Rule:
    """A pattern and how sure a match makes us. A group named `id` captures
    the account and, in an endpoint, one named `event` the event.
    Vendor-owned hosts are high; a file name or path shape that a site can
    serve from its own domain is medium."""

    pattern: str
    confidence: str = HIGH
    # The vendor domain, when the rule is for one.
    host: str = ""
    regex: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.confidence not in CONFIDENCE_LEVELS:
            raise ValueError(f"confidence must be one of {CONFIDENCE_LEVELS}")
        object.__setattr__(self, "regex", re.compile(self.pattern))

    def in_url(self, url: str) -> re.Match[str] | None:
        """A match in the URL itself, not in another URL quoted in its query
        string (a redirect or an image proxy)."""
        path = url.partition("?")[0]
        found = self.regex.search(url[: len(path) + _QUERY_MAX])
        return found if found and found.start() <= len(path) else None


def endpoint(host: str, path: str = "", confidence: str = HIGH) -> Rule:
    """A rule for requests to `host` or its subdomains; `path` is a pattern
    the path must start with."""
    return Rule(rf"^(?:[^/]+\.)?{re.escape(host)}(?=/|$){path}", confidence, host)


def on_host(host: str, domains: Sequence[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def _group(match: re.Match[str], name: str = "id") -> str | None:
    return match.groupdict().get(name) or None


@dataclass(frozen=True)
class Hit:
    """One event in a request."""

    event: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PageMatch:
    """A provider found in a page's markup."""

    provider: MartechProvider
    evidence: str
    account_id: str | None
    confidence: str


@dataclass(frozen=True)
class ProviderMatch:
    """A provider found in a request."""

    provider: MartechProvider
    role: str  # SCRIPT (its code was loaded) or BEACON (it was sent data)
    confidence: str
    evidence: str  # host and path; query strings can hold personal data
    account_ids: tuple[str, ...]
    events: tuple[str, ...]
    kind: str
    hits: tuple[Hit, ...] = field(default=(), repr=False, compare=False)
    failed: bool = False  # the request failed or was blocked

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider.id,
            "name": self.provider.name,
            "category": self.provider.category,
            "role": self.role,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "account_ids": list(self.account_ids),
            "events": list(self.events),
            "kind": self.kind,
            "failed": self.failed,
            "rule_version": self.provider.version,
        }


@dataclass(frozen=True)
class MartechProvider:
    id: str
    name: str
    # analytics, ads, heatmap, tag_manager, marketing_automation,
    # personalization, identity, experimentation, chat, payment, video
    category: str
    version: str = "1"
    # What the vendor uses the data for (a consent purpose), and the vendor
    # name consent records use. None: not a consent-relevant tracker.
    purpose: str | None = None
    vendor: str = ""
    # Vendor domains, and path fragments when only part of a domain tracks.
    hosts: tuple[str, ...] = ()
    host_paths: tuple[str, ...] = ()
    # Matched against script and iframe URLs and inline script text.
    scripts: tuple[Rule, ...] = ()
    # Matched against inline script text only.
    inline: tuple[Rule, ...] = ()
    # Matched against `host/path` of requests that carry data.
    beacons: tuple[Rule, ...] = ()
    # Request fields, in order of preference (see TrackingRequest.values).
    id_fields: tuple[str, ...] = ()
    event_fields: tuple[str, ...] = ()
    # Put before an account taken from a request, where the vendor's UI shows
    # one the request leaves out.
    id_prefix: str = ""
    # The event a request stands for when it names none.
    default_event: str = ""
    # Patterns that mark this vendor's code inside a GTM Custom HTML tag, and
    # those that mark its once-per-page base code.
    html_markers: tuple[str, ...] = ()
    base_code: tuple[str, ...] = ()

    # -- pages ---------------------------------------------------------------

    def match_page(
        self, sources: Sequence[str], inline_scripts: Sequence[str]
    ) -> Iterator[PageMatch]:
        """Every place the provider appears in script/iframe URLs or inline
        script text."""
        for url in sources:
            m = self.match(TrackingRequest(url))
            if m and m.role == BEACON:  # an iframe or script that is itself a hit
                account = m.account_ids[0] if m.account_ids else None
                yield PageMatch(self, m.evidence, account, m.confidence)
        for rule in self.scripts:
            for url in sources:
                if found := rule.in_url(url):
                    yield self._on_page(rule, found)
        for rule in (*self.scripts, *self.inline):
            for text in inline_scripts:
                for found in rule.regex.finditer(text):
                    yield self._on_page(rule, found)

    def _on_page(self, rule: Rule, found: re.Match[str]) -> PageMatch:
        return PageMatch(self, found.group(0)[:_EVIDENCE_MAX], _group(found), rule.confidence)

    # -- requests ------------------------------------------------------------

    def match(self, request: TrackingRequest) -> ProviderMatch | None:
        role, rule, found = self._role(request)
        if role is None:
            return None
        ids = (_group(found),) if _group(found) else ()
        hits: list[Hit] = []
        kind = UNKNOWN
        if role == BEACON:
            ids = tuple(dict.fromkeys(self.id_prefix + i for i in (*ids, *self.identify(request))))
            hits = self.parse(request)
            if (event := _group(found, "event")) and not any(h.event for h in hits):
                hits = [Hit(event, request.params)]
            kind = self.classify(hits)
        return ProviderMatch(
            provider=self,
            role=role,
            confidence=rule.confidence,
            evidence=request.address[:_EVIDENCE_MAX],
            account_ids=ids,
            events=tuple(dict.fromkeys(h.event for h in hits if h.event)),
            kind=kind,
            hits=tuple(hits),
        )

    def _role(self, request: TrackingRequest):
        for rule in self.scripts:
            if m := rule.in_url(request.url):
                return SCRIPT, rule, m
        if not request.loads_code:
            for rule in self.beacons:
                if m := rule.regex.search(request.address):
                    return BEACON, rule, m
        return None, None, None

    def identify(self, request: TrackingRequest) -> tuple[str, ...]:
        """The accounts (pixel, property, site, container) it is for."""
        for name in self.id_fields:
            if found := request.values(name):
                return tuple(found)
        return ()

    def parse(self, request: TrackingRequest) -> list[Hit]:
        """The events in the request; one with no name if it names none."""
        for name in self.event_fields:
            if found := request.values(name):
                return [Hit(event, request.params) for event in found]
        return [Hit(self.default_event, request.params)]

    def classify(self, hits: Sequence[Hit]) -> str:
        names = [re.sub(r"[^a-z]", "", h.event.lower()) for h in hits if h.event]
        if not names:
            return UNKNOWN
        return PAGE_VIEW if all(n in _PAGE_VIEW_NAMES for n in names) else INTERACTION
