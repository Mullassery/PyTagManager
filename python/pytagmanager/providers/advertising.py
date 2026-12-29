"""Advertising pixels."""

from __future__ import annotations

import re

from pytagmanager.providers.base import (
    BEACON,
    Hit,
    MartechProvider,
    ProviderMatch,
    Rule,
    endpoint,
)
from pytagmanager.providers.request import TrackingRequest


class _Meta(MartechProvider):
    def match(self, request: TrackingRequest) -> ProviderMatch | None:
        found = super().match(request)
        return None if found and found.role == BEACON and not found.account_ids else found


class _X(MartechProvider):
    """`events` is JSON text: `[["pageview",{}]]`."""

    def parse(self, request: TrackingRequest) -> list[Hit]:
        name = re.search(r"[A-Za-z][\w-]*", request.params.get("events", ""))
        return [Hit(name[0] if name else "", request.params)]


def _pixel(id: str, name: str, **fields) -> MartechProvider:
    fields.setdefault("vendor", id)
    return MartechProvider(id=id, name=name, category="ads", purpose="advertising", **fields)


def _network(id: str, *hosts: str) -> MartechProvider:
    """An ad network known by domain, for consent checks only."""
    return _pixel(id, id, hosts=hosts)


PROVIDERS = (
    _Meta(
        id="meta",
        name="Meta Pixel",
        category="ads",
        purpose="advertising",
        vendor="meta",
        hosts=("facebook.com", "facebook.net"),
        scripts=(Rule(r"connect\.facebook\.net/[^\"'\s]+/fbevents\.js"),),
        inline=(Rule(r"\bfbq\(\s*['\"]init['\"](?:\s*,\s*['\"]?(?P<id>\d+))?"),),
        beacons=(endpoint("facebook.com", "/tr/?$"), endpoint("facebook.net", "/tr/?$")),
        id_fields=("id",),
        event_fields=("ev",),
        html_markers=(r"\bfbq\(", r"connect\.facebook\.net"),
        base_code=(r"fbq\(\s*['\"]init",),
    ),
    _pixel(
        "tiktok",
        "TikTok Pixel",
        hosts=("tiktok.com", "tiktokw.us"),
        scripts=(
            Rule(
                r"analytics\.tiktok\.com/i18n/pixel(?:/events\.js\?(?:[^\"'#\s]*&)?sdkid=(?P<id>\w+))?"
            ),
        ),
        inline=(Rule(r"\bttq\.load\(\s*['\"](?P<id>\w+)"),),
        beacons=(endpoint("analytics.tiktok.com"), endpoint("analytics-ipv6.tiktokw.us")),
        id_fields=("context.pixel.code", "batch.context.pixel.code"),
        event_fields=("event", "batch.event"),
        html_markers=(r"\bttq\.", r"analytics\.tiktok\.com"),
        base_code=(r"\bttq\.load\(",),
    ),
    _pixel(
        "linkedin",
        "LinkedIn Insight Tag",
        hosts=("linkedin.com", "licdn.com"),
        scripts=(Rule(r"snap\.licdn\.com/li\.lms-analytics"),),
        inline=(Rule(r"_linkedin_partner_id\s*=\s*['\"]?(?P<id>\d+)"),),
        beacons=(Rule(r"^(?:px\d?|dc)\.ads\.linkedin\.com(?:/|$)"),),
        id_fields=("pid", "pids"),
        default_event="page_view",
        html_markers=(r"snap\.licdn\.com", r"_linkedin_partner_id"),
        base_code=(r"_linkedin_partner_id",),
    ),
    _pixel(
        "microsoft_ads",
        "Microsoft Ads",
        vendor="microsoft",
        hosts=("bat.bing.com", "bat.bing.net"),
        scripts=(Rule(r"bat\.bing\.com/bat\.js"),),
        inline=(Rule(r"\bUET\(\s*\{?(?:[^}]{0,200}?\bti['\"]?\s*:\s*['\"]?(?P<id>\d+))?"),),
        beacons=(endpoint("bat.bing.com"), endpoint("bat.bing.net")),
        id_fields=("ti",),
        event_fields=("ea", "evt"),
        html_markers=(r"bat\.bing\.com", r"\buetq\b"),
        base_code=(r"bat\.bing\.com/bat\.js",),
    ),
    _pixel(
        "pinterest",
        "Pinterest Tag",
        hosts=("pinterest.com", "pinimg.com"),
        scripts=(Rule(r"s\.pinimg\.com/ct/"),),
        inline=(Rule(r"\bpintrk\(\s*['\"]load['\"]\s*,\s*['\"](?P<id>\d+)"),),
        beacons=(endpoint("ct.pinterest.com"),),
        id_fields=("tid",),
        event_fields=("event",),
        html_markers=(r"\bpintrk\(",),
        base_code=(r"pintrk\(\s*['\"]load",),
    ),
    _pixel(
        "snap",
        "Snapchat Pixel",
        hosts=("snapchat.com", "sc-static.net"),
        scripts=(Rule(r"sc-static\.net/scevent"),),
        inline=(Rule(r"\bsnaptr\(\s*['\"]init['\"]\s*,\s*['\"](?P<id>[\w-]+)"),),
        beacons=(Rule(r"^tr\d?(?:-shadow)?\.snapchat\.com(?:/|$)", host="tr.snapchat.com"),),
        id_fields=("pid", "pids"),
        event_fields=("ev", "event_type"),
        html_markers=(r"sc-static\.net", r"\bsnaptr\("),
        base_code=(r"snaptr\(\s*['\"]init",),
    ),
    _pixel(
        "criteo",
        "Criteo",
        hosts=("criteo.com", "criteo.net"),
        scripts=(
            Rule(r"criteo\.(?:com|net)/js/ld/[^\"'\s?]*(?:\?(?:[^\"'#\s]*&)?a=(?P<id>\d+))?"),
        ),
        inline=(
            Rule(
                r"['\"]?event['\"]?\s*:\s*['\"]setAccount['\"]\s*,\s*['\"]?account['\"]?\s*:\s*['\"]?(?P<id>\d+)"
            ),
        ),
        beacons=(endpoint("criteo.com", "/(?:m/)?event"),),
        id_fields=("a", "account"),
        event_fields=("events.event",),
        html_markers=(r"criteo",),
    ),
    _pixel(
        "taboola",
        "Taboola Pixel",
        hosts=("taboola.com",),
        scripts=(Rule(r"cdn\.taboola\.com/libtrc/unip/(?P<id>\d+)/"),),
        beacons=(endpoint("trc.taboola.com", r"/(?:actions-handler/)?(?P<id>\d+)?"),),
        event_fields=("en",),
        html_markers=(r"taboola",),
    ),
    _pixel(
        "outbrain",
        "Outbrain Pixel",
        hosts=("outbrain.com",),
        scripts=(Rule(r"amplify\.outbrain\.com/cp/obtp\.js"),),
        inline=(Rule(r"\bOB_ADV_ID\s*=\s*\[?\s*['\"](?P<id>\w+)"),),
        beacons=(endpoint("tr.outbrain.com"),),
        id_fields=("marketerId",),
        event_fields=("name",),
        html_markers=(r"outbrain",),
    ),
    _X(
        id="x",
        name="X Pixel",
        category="ads",
        purpose="advertising",
        vendor="x",
        hosts=("twitter.com", "t.co", "x.com"),
        host_paths=("/i/adsct",),
        scripts=(Rule(r"static\.ads-twitter\.com/[^\"'\s]*\.js"),),
        inline=(Rule(r"\btwq\(\s*['\"](?:init|config)['\"]\s*,\s*['\"](?P<id>\w+)"),),
        beacons=tuple(
            endpoint(h, r"/(?:1/)?i/adsct") for h in ("t.co", "analytics.twitter.com", "ads.x.com")
        ),
        id_fields=("txn_id",),
        html_markers=(r"static\.ads-twitter\.com", r"\btwq\("),
        base_code=(r"twq\(\s*['\"](?:init|config)",),
    ),
    _pixel(
        "rtb_house",
        "RTB House",
        hosts=("creativecdn.com",),
        scripts=(Rule(r"creativecdn\.com/tags\?(?:[^\"'#\s]*&)?id=(?:pr_)?(?P<id>\w+)"),),
        beacons=(endpoint("creativecdn.com", "/tags/v\\d"),),
        id_fields=("th",),
        html_markers=(r"creativecdn\.com",),
    ),
    _pixel(
        "reddit",
        "Reddit Pixel",
        hosts=("alb.reddit.com", "redditstatic.com"),
        scripts=(Rule(r"redditstatic\.com/ads/pixel\.js"),),
        inline=(Rule(r"\brdt\(\s*['\"]init['\"]\s*,\s*['\"](?P<id>\w+)"),),
        beacons=(endpoint("alb.reddit.com"),),
        id_fields=("id",),
        event_fields=("event",),
        html_markers=(r"redditstatic\.com/ads", r"\brdt\("),
        base_code=(r"rdt\(\s*['\"]init",),
    ),
    _pixel(
        "spotify",
        "Spotify Pixel",
        hosts=("byspotify.com", "pixels.spotify.com"),
        scripts=(Rule(r"pixel\.byspotify\.com/ping[\w.]*\.js"),),
        inline=(
            Rule(r"\bspdt\(\s*['\"]conf['\"]\s*,\s*\{\s*['\"]?key['\"]?\s*:\s*['\"](?P<id>\w+)"),
        ),
        beacons=(endpoint("pixels.spotify.com"),),
        id_fields=("key",),
        html_markers=(r"pixel\.byspotify\.com", r"\bspdt\("),
        base_code=(r"spdt\(\s*['\"]conf",),
    ),
    _network("xandr", "adnxs.com"),
    _network("amazon_ads", "amazon-adsystem.com"),
    _network("quantcast", "quantserve.com"),
    _network("the_trade_desk", "adsrvr.org"),
    _network("magnite", "rubiconproject.com"),
    _network("pubmatic", "pubmatic.com"),
)
