"""Analytics, session replay and tag management other than Google and Adobe."""

from __future__ import annotations

import re

from pytagmanager.providers.base import MEDIUM, MartechProvider, Rule, endpoint


def _service(host: str) -> Rule:
    """Any request to the vendor's domain, except the hosts that serve its
    files and its own website."""
    return Rule(rf"^(?!(?:cdn|static|www)[.-])(?:[^/]+\.)?{re.escape(host)}(?=/|$)", host=host)


def _by_host(
    id: str, name: str, *hosts: str, category: str = "analytics", **more
) -> MartechProvider:
    """A tool recognised by its own domains alone."""
    return MartechProvider(
        id=id,
        name=name,
        category=category,
        purpose="analytics",
        vendor=id,
        hosts=hosts,
        beacons=tuple(_service(h) for h in hosts),
        **more,
    )


PROVIDERS = (
    MartechProvider(
        id="clarity",
        name="Microsoft Clarity",
        category="heatmap",
        purpose="analytics",
        vendor="microsoft",
        hosts=("clarity.ms",),
        scripts=(Rule(r"www\.clarity\.ms/tag(?:/(?P<id>\w+))?"),),
        inline=(Rule(r"['\"]clarity['\"]\s*,\s*['\"]script['\"]\s*,\s*['\"](?P<id>\w+)"),),
        beacons=(endpoint("clarity.ms", "/collect"),),
        base_code=(r"clarity\.ms/tag",),
    ),
    MartechProvider(
        id="segment",
        name="Segment",
        category="analytics",
        purpose="analytics",
        vendor="segment",
        hosts=("segment.io", "segment.com"),
        scripts=(Rule(r"cdn\.segment\.com/analytics\.js(?:/v1/(?P<id>\w+))?"),),
        inline=(Rule(r"\banalytics\.load\(\s*['\"](?P<id>\w{20,})"),),
        beacons=(
            endpoint("segment.io", "/v1/"),
            Rule(r"^(?:api|events)[^/]*\.segment(?:apis)?\.com/v1/"),
        ),
        id_fields=("writeKey",),
        event_fields=("event", "batch.event", "type", "batch.type"),
    ),
    MartechProvider(
        id="amplitude",
        name="Amplitude",
        category="analytics",
        purpose="analytics",
        vendor="amplitude",
        hosts=("amplitude.com",),
        scripts=(Rule(r"cdn\.amplitude\.com(?:/script/(?P<id>\w+)\.js)?"),),
        inline=(Rule(r"\bamplitude(?:\.getInstance\(\))?\.init\(\s*['\"](?P<id>\w+)"),),
        beacons=(Rule(r"^api\d?(?:\.[a-z]+)?\.amplitude\.com(?:/|$)"),),
        id_fields=("api_key", "client"),
        event_fields=("events.event_type",),
    ),
    MartechProvider(
        id="mixpanel",
        name="Mixpanel",
        category="analytics",
        purpose="analytics",
        vendor="mixpanel",
        hosts=("mixpanel.com",),
        scripts=(Rule(r"cdn\.mxpnl\.com"),),
        inline=(Rule(r"\bmixpanel\.init\(\s*['\"](?P<id>\w+)"),),
        beacons=(endpoint("mixpanel.com", "/(?:track|engage|groups|record)"),),
        id_fields=("properties.token", "$token", "token"),
        event_fields=("event",),
    ),
    _by_host(
        "heap",
        "Heap",
        "heap.io",
        "heapanalytics.com",
        "heap-api.com",
        scripts=(Rule(r"cdn\.heapanalytics\.com/js/heap-(?P<id>\d+)\.js"),),
        id_fields=("a",),
    ),
    _by_host(
        "fullstory",
        "FullStory",
        "fullstory.com",
        category="heatmap",
        scripts=(Rule(r"edge\.fullstory\.com/s/fs\.js"),),
        id_fields=("OrgId",),
    ),
    MartechProvider(
        id="hotjar",
        name="Hotjar",
        category="heatmap",
        purpose="analytics",
        vendor="hotjar",
        hosts=("hotjar.com", "hotjar.io"),
        scripts=(
            Rule(r"static\.hotjar\.com(?:/c/hotjar-(?P<id>\d+)\.js)?"),
            Rule(r"script\.hotjar\.com/"),
        ),
        inline=(Rule(r"\bhjid['\"]?\s*:\s*(?P<id>\d+)"),),
        beacons=(
            Rule(r"^[^/]+\.hotjar\.(?:com|io)/.*?sites/(?P<id>\d+)/"),
            _service("hotjar.com"),
            _service("hotjar.io"),
        ),
        id_fields=("site_id",),
        base_code=(r"static\.hotjar\.com",),
    ),
    _by_host(
        "posthog",
        "PostHog",
        "posthog.com",
        scripts=(Rule(r"[\w-]+\.i\.posthog\.com/(?:static/array\.js|array/(?P<id>\w+)/)"),),
        inline=(Rule(r"\bposthog\.init\(\s*['\"](?P<id>\w+)"),),
        id_fields=("api_key", "token", "properties.token"),
        event_fields=("event", "batch.event"),
    ),
    MartechProvider(
        id="matomo",
        name="Matomo",
        category="analytics",
        purpose="analytics",
        vendor="matomo",
        hosts=("matomo.cloud",),
        scripts=(
            Rule(r"cdn\.matomo\.cloud/[^\"'\s]*\.js"),
            Rule(r"(?:^|/)(?:matomo|piwik)(?:\.min)?\.js", MEDIUM),
        ),
        inline=(Rule(r"_paq\.push\(\s*\[\s*['\"]setSiteId['\"]\s*,\s*['\"]?(?P<id>\d+)"),),
        beacons=(
            endpoint("matomo.cloud", r"/.*(?:matomo|piwik)\.php$"),
            Rule(r"/(?:matomo|piwik)\.php$", MEDIUM),
        ),
        id_fields=("idsite",),
        event_fields=("e_a", "idgoal"),
        default_event="page_view",
    ),
    _by_host(
        "plausible",
        "Plausible",
        "plausible.io",
        scripts=(Rule(r"plausible\.io/js/[^\"'\s]*\.js"),),
        id_fields=("d", "domain"),
        event_fields=("n", "name"),
    ),
    MartechProvider(
        id="piano",
        name="Piano Analytics (AT Internet)",
        category="analytics",
        purpose="analytics",
        vendor="piano",
        hosts=("xiti.com", "at-o.net", "pa-cd.com", "aticdn.net"),
        scripts=(
            Rule(r"tag\.aticdn\.net/[^\"'\s]*\.js"),
            Rule(r"(?:^|/)(?:piano-analytics|smarttag)(?:\.min)?\.js", MEDIUM),
        ),
        inline=(
            Rule(
                r"\bpa\.setConfigurations\(\s*\{(?:[^}]{0,400}?\bsite['\"]?\s*:\s*['\"]?(?P<id>\d+))?"
            ),
            Rule(r"\bATInternet\.Tracker\.Tag\("),
        ),
        beacons=(endpoint("xiti.com"), endpoint("at-o.net"), endpoint("pa-cd.com")),
        id_fields=("s",),
        event_fields=("events.name",),
        default_event="page_view",
    ),
    MartechProvider(
        id="tealium",
        name="Tealium iQ",
        category="tag_manager",
        purpose="analytics",
        vendor="tealium",
        hosts=("tealiumiq.com",),
        scripts=(
            Rule(r"tags\.tiqcdn\.com/utag/(?P<id>[\w.-]+/[\w.-]+)/[\w.-]+/utag[\w.]*\.js"),
            Rule(r"(?:^|/)utag\.js", MEDIUM),
        ),
        inline=(
            Rule(r"\butag_data\s*=", MEDIUM),
            Rule(r"tags\.tiqcdn\.com/utag/(?P<id>[\w.-]+/[\w.-]+)/"),
        ),
        beacons=(
            endpoint("tealiumiq.com", r"/(?P<id>[\w.-]+/[\w.-]+)/\d+/i\.gif$"),
            endpoint("tealiumiq.com", "/event"),
        ),
        id_fields=("tealium_account",),
        event_fields=("tealium_event",),
    ),
    MartechProvider(
        id="ensighten",
        name="Ensighten",
        category="tag_manager",
        scripts=(Rule(r"nexus\.ensighten\.com/(?P<id>[\w.-]+)/[^\"'\s]*Bootstrap\.js"),),
    ),
    _by_host(
        "statcounter",
        "StatCounter",
        "statcounter.com",
        scripts=(Rule(r"statcounter\.com/counter/counter[\w.]*\.js"),),
    ),
    _by_host(
        "simpleanalytics",
        "Simple Analytics",
        "simpleanalytics.com",
        "simpleanalyticscdn.com",
        scripts=(Rule(r"simpleanalytics(?:cdn)?\.com/[^\"'\s?]*\.js"),),
    ),
    _by_host(
        "umami", "Umami", "umami.is", "umami.dev", scripts=(Rule(r"cloud\.umami\.is/script\.js"),)
    ),
)
