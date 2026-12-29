"""Marketing automation."""

from __future__ import annotations

from pytagmanager.providers.base import MartechProvider, Rule, endpoint


def _automation(id: str, name: str, **fields) -> MartechProvider:
    return MartechProvider(
        id=id, name=name, category="marketing_automation", purpose="analytics", vendor=id, **fields
    )


PROVIDERS = (
    _automation(
        "hubspot",
        "HubSpot",
        hosts=("track.hubspot.com", "track-eu1.hubspot.com", "hs-analytics.net", "hs-scripts.com"),
        scripts=(
            Rule(r"js(?:-[a-z0-9]+)?\.hs-scripts\.com/(?P<id>\d+)\.js"),
            Rule(r"js(?:-[a-z0-9]+)?\.hs-analytics\.net/analytics/[^\"'\s]*?(?P<id>\d+)\.js"),
        ),
        beacons=(Rule(r"^track(?:-[a-z0-9]+)?\.hubspot\.com/__pt[a-z]\.gif"),),
        id_fields=("a",),
        event_fields=("n",),
        default_event="page_view",
    ),
    _automation(
        "marketo",
        "Marketo",
        hosts=("mktoresp.com", "marketo.net"),
        scripts=(Rule(r"munchkin\.marketo\.net/[^\"'\s]*munchkin[^\"'\s/]*\.js"),),
        inline=(Rule(r"\bMunchkin\.init\(\s*['\"](?P<id>\d{3}-[A-Z]{3}-\d{3})"),),
        beacons=(endpoint("mktoresp.com", r"/webevents/(?P<event>\w+)"),),
        id_fields=("_mchId",),
    ),
    _automation(
        "salesforce_marketing_cloud",
        "Salesforce Marketing Cloud",
        hosts=("igodigital.com",),
        scripts=(Rule(r"(?P<id>\d+)\.collect\.igodigital\.com/collect\.js"),),
        inline=(Rule(r"_etmc\.push\(\s*\[\s*['\"]setOrgId['\"]\s*,\s*['\"]?(?P<id>\d+)"),),
        beacons=(endpoint("collect.igodigital.com", r"/c2/(?P<id>\d+)/(?P<event>\w+)"),),
    ),
    _automation(
        "braze",
        "Braze",
        hosts=("braze.com", "braze.eu", "appboycdn.com"),
        scripts=(Rule(r"js\.appboycdn\.com/web-sdk/[^\"'\s]*\.js"),),
        inline=(Rule(r"\b(?:braze|appboy)\.initialize\(\s*['\"](?P<id>[\w-]+)"),),
        beacons=(endpoint("braze.com", r"/api/v\d+/"), endpoint("braze.eu", r"/api/v\d+/")),
        id_fields=("api_key",),
        event_fields=("events.name",),
    ),
    _automation(
        "brevo",
        "Brevo",
        hosts=("in-automate.brevo.com", "in-automate.sendinblue.com", "sibautomation.com"),
        scripts=(
            Rule(r"sibautomation\.com/sa\.js(?:\?(?:[^\"'#\s]*&)?key=(?P<id>\w+))?"),
            Rule(r"cdn\.brevo\.com/js/sdk-loader\.js"),
        ),
        inline=(
            Rule(r"\bsib\.client_key\s*=\s*['\"](?P<id>\w+)"),
            Rule(
                r"\bBrevo\.push\(\s*\[\s*['\"]init['\"]\s*,\s*\{(?:[^}]{0,200}?client_key['\"]?\s*:\s*['\"](?P<id>\w+))?"
            ),
        ),
        beacons=(endpoint("in-automate.brevo.com"), endpoint("in-automate.sendinblue.com")),
        id_fields=("key",),
        event_fields=("event",),
        default_event="page_view",
    ),
)
