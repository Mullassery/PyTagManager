"""What a captured analytics request says: which GA4 events it carries,
whether it was delivered, and whether a request belongs to another analytics
or advertising vendor. Shared by the observation session, the correlation
layer and the diagnosis rules so they agree on what counts as "a GA4 hit".
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from pytagmanager.observability.events import TrackingEvent

# Events gtag.js sends by itself; they say nothing about whether a business
# event's own parameters arrived.
AUTOMATIC_EVENTS = frozenset(
    {"user_engagement", "scroll", "session_start", "first_visit", "page_view"}
)

_LOADER_RE = re.compile(r"/(gtm\.js|gtag/js)(\?|$)|googletagmanager\.com/a\?")
_SCRIPT_PATH_RE = re.compile(r"\.(m?js|css|map|html?)$|^/tag/", re.IGNORECASE)
_ADOBE_HOSTS = ("omtrdc.net", "2o7.net", "adobedc.net")
_ADOBE_PATH_RE = re.compile(r"^/b/ss/|^/ee/(.+/)?v\d+/(interact|collect)$")

# GA4 hit parameter -> the name the site uses in its dataLayer.
_GA4_NAMES = {
    "cu": "currency",
    "dl": "page_location",
    "dt": "page_title",
    "dr": "page_referrer",
    "ul": "language",
    "sr": "screen_resolution",
    "uid": "user_id",
    "cid": "client_id",
    "sid": "session_id",
    "_et": "engagement_time_msec",
}
_GA4_PREFIXES = ("epn.", "ep.", "upn.", "up.")
# dataLayer keys that instruct gtag.js/GTM and are never sent as parameters.
_CONTROL_KEYS = frozenset(
    {
        "event",
        "items",
        "send_to",
        "event_callback",
        "event_timeout",
        "eventCallback",
        "eventTimeout",
        "transport_type",
        "non_interaction",
        "groups",
        "debug_mode",
    }
)


def is_loader(url: str) -> bool:
    """A request that loads or pings GTM/gtag.js: it carries no hit."""
    return bool(_LOADER_RE.search(url))


def parse_request_hits(url: str, body: str | None = None) -> list[dict[str, Any]]:
    """The GA4 events in one request, one per body line for a batch, as
    `{"event", "params"}`. Empty for loaders and for the copies Google
    Signals sends to doubleclick.net."""
    from pytagmanager.runtime.tag_timeline import parse_hit

    if is_loader(url):
        return []
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host == "doubleclick.net" or host.endswith(".doubleclick.net"):
        return []
    hits = [h for h in parse_hit(url, body) if h["vendor"] == "ga4"]
    if hits:
        return [{"event": h["event"], "params": h["params"]} for h in hits]
    params = dict(parse_qsl(parts.query))
    return [{"event": params.get("en", ""), "params": params}]


def request_hits(event: TrackingEvent) -> list[dict[str, Any]]:
    """The GA4 hits of one `network_request` event."""
    payload = event.payload
    if "hits" in payload:
        return list(payload["hits"])
    if is_loader(str(payload.get("url", ""))):
        return []
    params = payload.get("params") or {}
    return [{"event": params.get("en") or event.event_name, "params": params}]


def request_failure(event: TrackingEvent) -> str | None:
    """Why the request did not deliver its data, or None. A request the
    browser aborted is not counted: beacons sent while leaving a page are
    reported as aborted even when they arrive."""
    failure = event.payload.get("failure")
    if failure:
        return None if "ERR_ABORTED" in str(failure) else str(failure)
    status = event.payload.get("status")
    return f"HTTP {status}" if isinstance(status, int) and status >= 400 else None


def carries_delivered_hit(event: TrackingEvent) -> bool:
    return bool(request_hits(event)) and request_failure(event) is None


def other_tracking_vendor(url: str) -> str | None:
    """The analytics or advertising vendor other than Google that this
    request sends data to, or None. Loading a vendor's script does not
    count: only a request that carries data shows its tracking works."""
    from pytagmanager.cmp.tag_consent import DEFAULT_VENDOR_RULES
    from pytagmanager.runtime.tag_timeline import _AD_HOSTS

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host or _SCRIPT_PATH_RE.search(parts.path) or host.startswith(("cdn.", "static.")):
        return None
    if _ADOBE_PATH_RE.search(parts.path) or any(
        host == h or host.endswith("." + h) for h in _ADOBE_HOSTS
    ):
        return "adobe"
    for rule in DEFAULT_VENDOR_RULES:
        if rule.vendor == "google" or not rule.matches(host, parts.path):
            continue
        # Advertising hosts also serve embeds and share buttons, so those
        # need the path of a pixel as well.
        if rule.purpose == "analytics" or _AD_HOSTS.search(url):
            return rule.vendor
    return None


def pushed_values(payload: Mapping[str, Any]) -> dict[str, Any]:
    """A dataLayer push's values by GA4 parameter name. GA4 ecommerce data
    may sit under `ecommerce` (the GTM shape) or at the top level."""
    ecommerce = payload.get("ecommerce")
    flat = {k: v for k, v in payload.items() if k != "ecommerce"}
    if isinstance(ecommerce, Mapping):
        flat = {**ecommerce, **flat}
    return flat


def sendable_values(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The pushed values that can appear as parameters of a GA4 hit."""
    return {
        k: v
        for k, v in pushed_values(payload).items()
        if k not in _CONTROL_KEYS
        and not k.startswith(("gtm.", "_"))
        and v not in (None, "")
        and not isinstance(v, (dict, list))
    }


def sent_values(params: Mapping[str, Any]) -> dict[str, Any]:
    """A GA4 hit's parameters under their dataLayer names."""
    out: dict[str, Any] = {}
    for key, value in params.items():
        prefix = next((p for p in _GA4_PREFIXES if key.startswith(p)), "")
        out[key[len(prefix) :] if prefix else _GA4_NAMES.get(key, key)] = value
    return out


def same_value(pushed: Any, sent: Any) -> bool:
    """Whether a hit carries the pushed value, allowing for how GA4 writes
    it: numbers as text, booleans in lower case, long text cut short."""
    try:
        if not isinstance(pushed, bool):
            return abs(float(pushed) - float(sent)) < 1e-6
    except (TypeError, ValueError):
        pass
    a, b = str(pushed).strip().lower(), str(sent).strip().lower()
    return a == b or (len(b) >= 100 and a.startswith(b))


def hit_signature(params: Mapping[str, Any]) -> frozenset[tuple[str, str]]:
    """A hit's content without the parameters that change on every send."""
    from pytagmanager.runtime.tag_timeline import _VOLATILE

    return frozenset((k, str(v)) for k, v in params.items() if k not in _VOLATILE)


def hits_named(events: Sequence[TrackingEvent], name: str) -> list[dict[str, Any]]:
    return [h for e in events for h in request_hits(e) if h["event"] == name]
