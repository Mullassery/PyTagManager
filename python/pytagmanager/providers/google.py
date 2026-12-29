"""Google: GA4, Universal Analytics, Tag Manager, Google tag, Ads, Floodlight."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl

from pytagmanager.providers.base import (
    BEACON,
    MEDIUM,
    Hit,
    MartechProvider,
    ProviderMatch,
    Rule,
    endpoint,
    on_host,
)
from pytagmanager.providers.request import TrackingRequest

COLLECT_HOSTS = ("google-analytics.com", "analytics.google.com")


def _gtag(prefix: str) -> tuple[Rule, Rule]:
    """gtag.js loaded for an account, and `gtag('config', ...)`."""
    account = rf"(?P<id>{prefix}-[A-Z0-9]+)"
    return (
        Rule(rf"(?:googletagmanager\.com)?/gtag/js\?(?:[^\"'#\s]*&)?id={account}"),
        Rule(rf"gtag\(\s*['\"]config['\"]\s*,\s*['\"]{account}"),
    )


class _GA4(MartechProvider):
    """`/g/collect`, on Google's hosts or a site's own server-side GTM. One
    request can batch events, one per body line."""

    def match(self, request: TrackingRequest) -> ProviderMatch | None:
        found = super().match(request)
        if found is None or found.role != BEACON:
            return found
        # Google Signals sends copies of a hit to doubleclick.net.
        if on_host(request.host, ("doubleclick.net",)) or not any(
            i.startswith("G-") for i in found.account_ids
        ):
            return None
        return found

    def parse(self, request: TrackingRequest) -> list[Hit]:
        if request.path.endswith("/mp/collect"):
            return super().parse(request)
        lines = [ln for ln in (request.body or "").splitlines() if ln.strip()] or [""]
        batch = [{**request.query, **dict(parse_qsl(ln, keep_blank_values=True))} for ln in lines]
        return [Hit(params.get("en", ""), params) for params in batch]


class _UniversalAnalytics(MartechProvider):
    def match(self, request: TrackingRequest) -> ProviderMatch | None:
        found = super().match(request)
        if found and found.role == BEACON:
            return found if any(i.startswith("UA-") for i in found.account_ids) else None
        return found


GTM_NOSCRIPT = Rule(
    r"(?:googletagmanager\.com)?/ns\.html\?(?:[^\"'#\s]*&)?id=(?P<id>GTM-[A-Z0-9]+)"
)

_GA4_JS, _GA4_CONFIG = _gtag("G")
_UA_JS, _UA_CONFIG = _gtag("UA")
_GT_JS, _GT_CONFIG = _gtag("GT")
_AW_JS, _AW_CONFIG = _gtag("AW")
# UA- ids have a second dash.
_UA_JS = Rule(_UA_JS.pattern.replace("[A-Z0-9]+", r"\d+-\d+"))
_UA_CONFIG = Rule(_UA_CONFIG.pattern.replace("[A-Z0-9]+", r"\d+-\d+"))

# Requests of the Google tag chain that the observation session records in
# full: collect endpoints on any host (a server-side GTM proxy keeps the path)
# and the container and gtag.js loaders.
OBSERVED = (
    Rule(r"google-analytics\.com/g/collect"),
    Rule(r"google-analytics\.com/mp/collect"),
    Rule(r"analytics\.google\.com/g/collect"),
    Rule(r"googletagmanager\.com/gtm\.js"),
    Rule(r"googletagmanager\.com/gtag/js"),
    Rule(r"googletagmanager\.com/a\?"),
    Rule(r"/g/collect(\?|$)"),
    Rule(r"/mp/collect(\?|$)"),
    Rule(r"/[^/?]*\.js\?(?:[^#]*&)?id=GTM-[A-Z0-9]+"),
    Rule(r"/gtag/js\?"),
)

GTM = MartechProvider(
    id="gtm",
    name="Google Tag Manager",
    category="tag_manager",
    # Any file name on any host: server-side GTM serves the container from
    # the site's own domain, often renamed.
    scripts=(
        Rule(
            r"(?:googletagmanager\.com)?/[^/?\"'\s]*\.js\?(?:[^\"'#\s]*&)?id=(?P<id>GTM-[A-Z0-9]+)"
        ),
        GTM_NOSCRIPT,
    ),
)


def container_id(url: str) -> str | None:
    """The GTM container a script URL loads, from Google or any other host."""
    found = GTM.scripts[0].in_url(url)
    return found["id"] if found else None


def loads_google_tag(url: str) -> bool:
    """The request loads a GTM container or gtag.js: it is not a hit."""
    return bool(_LOADER.search(url)) or container_id(url) is not None


_LOADER = re.compile(r"/(gtm\.js|gtag/js)(\?|$)|googletagmanager\.com/a\?")

PROVIDERS = (
    _GA4(
        id="ga4",
        name="GA4",
        category="analytics",
        purpose="analytics",
        vendor="google",
        hosts=COLLECT_HOSTS,
        scripts=(_GA4_JS,),
        inline=(_GA4_CONFIG,),
        beacons=(
            *(endpoint(h, "/(?:g|mp)/collect$") for h in COLLECT_HOSTS),
            Rule(r"/g/collect$", MEDIUM),
        ),
        id_fields=("tid", "measurement_id"),
        event_fields=("en", "events.name"),
    ),
    _UniversalAnalytics(
        id="universal_analytics",
        name="Universal Analytics",
        category="analytics",
        purpose="analytics",
        vendor="google",
        scripts=(Rule(r"google-analytics\.com/(?:analytics|ga|urchin)\.js"), _UA_JS),
        inline=(
            _UA_CONFIG,
            Rule(r"\bga\(\s*['\"]create['\"]\s*,\s*['\"](?P<id>UA-\d+-\d+)"),
            Rule(r"_setAccount['\"]\s*,\s*['\"](?P<id>UA-\d+-\d+)"),
        ),
        beacons=(
            endpoint("google-analytics.com", r"/(?:[jr]/)?collect$"),
            endpoint("google-analytics.com", r"/(?:r/)?__utm\.gif$"),
        ),
        id_fields=("tid", "utmac"),
        event_fields=("t",),
        default_event="pageview",
    ),
    GTM,
    MartechProvider(
        id="google_ads",
        name="Google Ads",
        category="ads",
        purpose="advertising",
        vendor="google",
        hosts=("doubleclick.net", "googleadservices.com", "googlesyndication.com"),
        scripts=(_AW_JS, Rule(r"googleadservices\.com/pagead/conversion(?:_async)?\.js")),
        inline=(
            _AW_CONFIG,
            Rule(r"send_to['\"]?\s*:\s*\[?\s*['\"](?P<id>AW-\d+)"),
            Rule(r"googleadservices\.com/pagead/conversion"),
        ),
        beacons=tuple(
            endpoint(h, r"/pagead/(?:1p-|viewthrough)?conversion/(?P<id>\d+)")
            for h in ("googleadservices.com", "doubleclick.net", "google.com")
        ),
        id_prefix="AW-",
        default_event="conversion",
        html_markers=(r"googleadservices\.com", r"doubleclick\.net"),
    ),
    MartechProvider(
        id="floodlight",
        name="Floodlight",
        category="ads",
        purpose="advertising",
        vendor="google",
        inline=(Rule(r"[a-z0-9.-]*\bfls\.doubleclick\.net"),),
        beacons=(
            endpoint("fls.doubleclick.net", r"(?:.*?;src=(?P<id>\d+))?"),
            endpoint("ad.doubleclick.net", r"/(?:ddm/)?activity(?:.*?;src=(?P<id>\d+))?"),
        ),
        default_event="activity",
    ),
    MartechProvider(
        id="google_display",
        name="Google Display Ads",
        category="ads",
        purpose="advertising",
        vendor="google",
        beacons=(
            endpoint("googleads.g.doubleclick.net", r"(?!/pagead/(?:viewthrough)?conversion/)"),
            endpoint("doubleclick.net", r"/pagead/(?!(?:viewthrough)?conversion/)"),
            endpoint("googleadservices.com", r"(?!/pagead/conversion/)"),
        ),
    ),
    MartechProvider(
        id="google_tag",
        name="Google tag",
        category="tag_manager",
        purpose="analytics",
        vendor="google",
        hosts=("googletagmanager.com",),
        host_paths=("/g/collect",),
        scripts=(_GT_JS,),
        inline=(_GT_CONFIG,),
    ),
)

__all__ = [
    "COLLECT_HOSTS",
    "GTM",
    "GTM_NOSCRIPT",
    "OBSERVED",
    "PROVIDERS",
    "container_id",
    "loads_google_tag",
]
