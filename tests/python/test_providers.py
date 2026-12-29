"""The provider registry: what each vendor's direct install, install through
GTM and bare network traffic are recognised as, and what must not be. The
GTM rows run in real Chromium with every request answered locally."""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from click.testing import CliRunner
from provider_fixtures import INSTALLS, NO_VENDOR_PAGE, NOT_TRACKING
from pytagmanager.cli import main
from pytagmanager.cmp.collector import _classify_request
from pytagmanager.cmp.tag_consent import DEFAULT_VENDOR_RULES, vendor_rules_from_registry
from pytagmanager.observability.analytics_requests import other_tracking_vendor
from pytagmanager.providers import (
    BEACON,
    SCRIPT,
    MartechProvider,
    ProviderRegistry,
    ProviderTraffic,
    Rule,
    TrackingRequest,
    endpoint,
    load_providers,
    registry,
    summarize,
)
from pytagmanager.runtime import red_flags, tag_timeline
from pytagmanager.tagexec.duplicates import find_duplicate_candidates
from pytagmanager.tagexec.report import render_static_scan_report
from pytagmanager.tagexec.static_scan import scan_html, with_network

CONTAINER = "https://www.googletagmanager.com/gtm.js?id=GTM-TEST123"
# Ad exchanges known by domain for consent checks only.
HOST_ONLY = {"xandr", "amazon_ads", "quantcast", "the_trade_desk", "magnite", "pubmatic"}


def _direct_page(install) -> str:
    src = f'<script async src="{install.script}"></script>' if install.script else ""
    inline = f"<script>{install.inline}</script>" if install.inline else ""
    return f"<html><head>{src}{inline}</head><body></body></html>"


def _on_page(html: str) -> dict[str, set]:
    """{provider: accounts} in the markup, by the registry id."""
    result = scan_html(html, "https://shop.test/")
    ids = {p.name: p.id for p in registry}
    found: dict[str, set] = {}
    for v in result.vendors:
        found.setdefault(ids[v.vendor], set()).update({v.account_id} - {None})
    if result.gtm_containers:
        found["gtm"] = set(result.gtm_container_ids)
    return found


def _on_network(url: str, body: str | None = None) -> dict[str, set]:
    return {m.provider.id: set(m.account_ids) for m in registry.match(url, body)}


def _serve_container(container: str):
    def handle(route) -> None:
        url = route.request.url
        if url == "https://shop.test/":
            html = f"<html><head><script src='{CONTAINER}'></script></head></html>"
            route.fulfill(status=200, content_type="text/html", body=html)
        else:
            body = container if url == CONTAINER else ""
            route.fulfill(status=200, content_type="text/javascript", body=body)

    return handle


@pytest.fixture(scope="module")
def through_gtm():
    """{index: (providers in the DOM, network matches)} for each install,
    injected by a stand-in container after load."""
    from playwright.sync_api import sync_playwright

    out = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        for index, install in enumerate(INSTALLS):
            steps = []
            if install.script:
                steps.append(
                    "var s=document.createElement('script');"
                    f"s.src={json.dumps(install.script)};document.head.appendChild(s);"
                )
            if install.beacon:
                options = {"mode": "no-cors", "method": "POST" if install.body else "GET"}
                if install.body:
                    options["body"] = install.body
                steps.append(f"fetch({json.dumps(install.beacon)},{json.dumps(options)});")
            container = "".join(steps)
            traffic = ProviderTraffic(registry)
            page.on("request", traffic.requested)
            page.route("**/*", _serve_container(container))
            page.goto("https://shop.test/", timeout=8000)
            expected = 1 + bool(install.script) + bool(install.beacon)
            deadline = time.monotonic() + 5
            while len(traffic.matches) < expected and time.monotonic() < deadline:
                page.wait_for_timeout(20)
            out[index] = (_on_page(page.content()), traffic.matches)
            page.remove_listener("request", traffic.requested)
            page.unroute("**/*")
        browser.close()
    return out


def _label(install) -> str:
    return f"{install.provider}-{INSTALLS.index(install)}"


# -- every provider, three ways ---------------------------------------------


def test_every_provider_has_a_fixture():
    assert {i.provider for i in INSTALLS} | HOST_ONLY == {p.id for p in registry}


@pytest.mark.parametrize("install", [i for i in INSTALLS if i.script or i.inline], ids=_label)
def test_direct_install(install):
    found = _on_page(_direct_page(install))
    assert set(found) == {install.provider}
    assert found[install.provider] == ({install.account} - {None})


@pytest.mark.parametrize("index", range(len(INSTALLS)), ids=lambda i: _label(INSTALLS[i]))
def test_loaded_through_gtm(index, through_gtm):
    install = INSTALLS[index]
    dom, network = through_gtm[index]
    assert {m.provider.id for m in network} == {"gtm", install.provider}
    assert "GTM-TEST123" in {i for m in network for i in m.account_ids}
    if install.script:
        assert set(dom) == {"gtm", install.provider}
    if install.beacon:
        (sent,) = [m for m in network if m.role == BEACON]
        assert sent.account_ids == ((install.sent_account,) if install.sent_account else ())


@pytest.mark.parametrize("install", [i for i in INSTALLS if i.beacon], ids=_label)
def test_network_only(install):
    (match,) = registry.match(install.beacon, install.body)
    assert (match.provider.id, match.role) == (install.provider, BEACON)
    assert match.account_ids == ((install.sent_account,) if install.sent_account else ())
    assert match.confidence in ("high", "medium")
    assert match.evidence and "?" not in match.evidence
    assert match.to_dict()["rule_version"] == match.provider.version


@pytest.mark.parametrize("install", [i for i in INSTALLS if i.script], ids=_label)
def test_a_script_is_not_data(install):
    (match,) = registry.match(install.script)
    assert (match.provider.id, match.role) == (install.provider, SCRIPT)
    assert other_tracking_vendor(install.script) is None


@pytest.mark.parametrize("url", NOT_TRACKING)
def test_near_misses_match_nothing(url):
    assert registry.match(url) == ()
    assert _on_page(f'<script src="{url}"></script><iframe src="{url}"></iframe>') == {}


def test_page_with_no_vendors():
    assert _on_page(NO_VENDOR_PAGE) == {}


def precision_and_recall(through_gtm) -> dict[str, tuple[float, float, int]]:
    """{provider: (precision, recall, cases)} over every fixture."""
    cases = [
        ({i.provider}, set(_on_page(_direct_page(i)))) for i in INSTALLS if i.script or i.inline
    ]
    cases += [
        ({"gtm", i.provider}, {m.provider.id for m in through_gtm[n][1]})
        for n, i in enumerate(INSTALLS)
    ]
    cases += [({i.provider}, set(_on_network(i.beacon, i.body))) for i in INSTALLS if i.beacon]
    cases += [(set(), set(_on_network(u))) for u in NOT_TRACKING]
    cases.append((set(), set(_on_page(NO_VENDOR_PAGE))))
    hit, extra, missed = Counter(), Counter(), Counter()
    for expected, found in cases:
        hit.update(expected & found)
        extra.update(found - expected)
        missed.update(expected - found)
    return {
        p: (
            hit[p] / max(hit[p] + extra[p], 1),
            hit[p] / max(hit[p] + missed[p], 1),
            hit[p] + missed[p],
        )
        for p in sorted({*hit, *extra, *missed})
    }


def test_precision_and_recall_per_provider(through_gtm, capsys):
    scores = precision_and_recall(through_gtm)
    with capsys.disabled():
        worst = min(min(p, r) for p, r, _ in scores.values())
        print(f"\nproviders: {len(scores)}, lowest precision or recall: {worst:.2f}")
    assert set(scores) == {p.id for p in registry} - HOST_ONLY
    assert {p: s for p, s in scores.items() if s[:2] != (1.0, 1.0)} == {}


# -- decoding ----------------------------------------------------------------


@pytest.mark.parametrize(
    "url, body",
    [
        ("https://a.test/?token=t1", None),
        ("https://a.test/", "token=t1&x=2"),
        ("https://a.test/", '{"token": "t1"}'),
        ("https://a.test/", '[{"token": "t1"}, {"token": "t1"}]'),
        ("https://a.test/", '{"token": "t1"}\n{"token": "t1"}'),
        ("https://a.test/", "data=%7B%22token%22%3A%22t1%22%7D"),
        ("https://a.test/?data=eyJ0b2tlbiI6InQxIn0%3D", None),
        (
            "https://a.test/",
            '--b\r\nContent-Disposition: form-data; name="token"\r\n\r\nt1\r\n--b--',
        ),
    ],
    ids=["query", "form", "json", "json_list", "json_lines", "json_in_form", "base64", "multipart"],
)
def test_every_body_format_is_read(url, body):
    assert TrackingRequest(url, body).values("token") == ["t1"]


@pytest.mark.parametrize("body", ["{broken", "[" * 100_000, "\x00\x01", "=", "data=%%%", "--b"])
def test_a_broken_body_is_not_an_error(body):
    request = TrackingRequest("https://api.segment.io/v1/t", body)
    assert request.values("writeKey") == []
    assert [m.provider.id for m in registry.match(request.url, body)] == ["segment"]


def test_one_request_can_serve_several_providers():
    body = json.dumps(
        {
            "query": {"personalization": {"schemas": ["https://ns.adobe.com/x"]}},
            "events": [{"xdm": {"eventType": "decisioning.propositionFetch"}}],
        }
    )
    url = "https://edge.adobedc.net/ee/v1/interact?configId=abc"
    assert set(_on_network(url, body)) == {"adobe_edge", "adobe_target"}
    assert set(_on_network(url, '{"events": []}')) == {"adobe_edge"}


def test_a_ga4_batch_keeps_every_event():
    (match,) = registry.match(
        "https://www.google-analytics.com/g/collect?v=2&tid=G-ABC123XYZ9",
        "en=page_view\r\nen=add_to_cart&epn.value=5",
    )
    assert match.events == ("page_view", "add_to_cart")
    assert match.kind == "interaction"


# -- the scanners that use the registry -------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://www.googletagmanager.com/gtm.js?id=GTM-ABC1234",
        "https://metrics.shop.test/gtm.js?id=GTM-ABC1234",
        "https://shop.test/x7f/k2.js?v=1&id=GTM-ABC1234&l=dataLayer",
    ],
)
def test_first_party_gtm_is_found_everywhere(url):
    result = scan_html(f'<script src="{url}"></script>', "https://shop.test/")
    assert result.gtm_container_ids == ("GTM-ABC1234",) or set(result.gtm_container_ids) == {
        "GTM-ABC1234"
    }
    assert red_flags._scripts([url])["gtm"] == ["GTM-ABC1234"]
    failed = red_flags.check([], [url], [{"url": url, "error": "blocked"}])
    assert "redflag.container_failed" in {f["rule"] for f in failed}


def _untracked(requests, failed=()):
    page = {
        "url": "https://shop.test/",
        "type": "",
        "entries": [],
        "requests": requests,
        "failed_hits": [{"url": u, "error": "blocked"} for u in failed],
    }
    return [
        f
        for f in tag_timeline.check_collection_gaps([page])
        if f["rule"] == "collection.page_untracked"
    ]


@pytest.mark.parametrize(
    "beacon",
    ["https://logs1412.xiti.com/event?s=1", "https://stats.shop.test/matomo.php?idsite=7&rec=1"],
    ids=["piano", "self_hosted_matomo"],
)
def test_a_site_measured_with_another_tool_is_not_untracked(beacon):
    assert _untracked([beacon]) == []
    assert len(_untracked([beacon], failed=[beacon])) == 1  # it never arrived


def test_loading_a_script_does_not_make_a_page_tracked():
    scripts = ["https://tag.aticdn.net/piano-analytics.js", "https://stats.shop.test/matomo.js"]
    assert len(_untracked(scripts)) == 1


class _SelfHosted(BaseHTTPRequestHandler):
    """A site with its own Matomo and a container on its own domain."""

    PAGE = b"""<html><script src="/m/k2.js?id=GTM-OWN1234"></script>
    <script src="/stats/matomo.js"></script></html>"""
    TRACKER = b"fetch('/stats/matomo.php',{method:'POST',body:'idsite=7&rec=1'})"

    def do_GET(self):
        is_page = self.path == "/"
        body = self.PAGE if is_page else self.TRACKER if "matomo.js" in self.path else b""
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if is_page else "text/javascript")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_page_capture_reads_accounts_from_request_bodies():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SelfHosted)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        (capture,) = tag_timeline.capture_pages(
            [f"http://127.0.0.1:{server.server_port}/"], wait_ms=500
        )
    finally:
        server.shutdown()
        server.server_close()
    assert capture.error is None
    rows = {r["id"]: (r["accounts"], r["sent_data"]) for r in summarize(capture.providers)}
    assert rows == {"gtm": (["GTM-OWN1234"], False), "matomo": (["7"], True)}
    assert capture.failed_hits == ()  # Chromium reports the 204 as aborted
    assert _untracked(capture.requests) == []


def test_blocked_requests_are_not_sent_data():
    class Request:
        post_data = None
        failure = "net::ERR_BLOCKED_BY_CLIENT"

        def __init__(self, url):
            self.url = url

    pixel = "https://www.facebook.com/tr/?id=1&ev=PageView"
    traffic = ProviderTraffic(registry)
    lost = Request(pixel)
    traffic.requested(lost)
    traffic.failed(lost)
    (row,) = summarize(traffic.matches)
    assert (row["sent_data"], row["requests_failed"]) == (False, True)
    page = with_network(scan_html("", "https://shop.test/"), traffic.matches)
    assert "Meta Pixel 1: request failed or was blocked" in render_static_scan_report(page)
    traffic.requested(Request(pixel))  # a retry that arrived
    (row,) = summarize(traffic.matches)
    assert (row["sent_data"], row["accounts"]) == (True, ["1"])


def _candidates(html):
    return [
        c
        for c in find_duplicate_candidates(scan_html(html, "https://shop.test/"))
        if "Meta" in c.description
    ]


def test_only_a_second_account_is_a_duplicate():
    script = "https://connect.facebook.net/en_US/fbevents.js"
    one = f"<script src='{script}'></script><script>fbq('init','111');</script>"
    assert _candidates(one) == []
    assert len(_candidates(one + "<script>fbq('init','222');</script>")) == 1


@pytest.mark.parametrize("provider", sorted(HOST_ONLY))
def test_ad_exchanges_are_advertising(provider):
    host = registry.get(provider).hosts[0]
    assert _classify_request(f"https://x.{host}/bid") == _classify_request(
        "https://ad.doubleclick.net/x"
    )


def test_hosts_match_whole_domains():
    for url in (
        "https://nothotjar.com/",
        "https://amplitude.com.test/",
        "https://www.bing.com/maps",
    ):
        assert _classify_request(url) == _classify_request("https://shop.test/")


# -- custom providers --------------------------------------------------------

CUSTOM = {
    "providers": [
        {
            "id": "acme",
            "name": "Acme Analytics",
            "category": "analytics",
            "purpose": "analytics",
            "version": "3",
            "hosts": ["acme.test"],
            "scripts": [r"cdn\.acme\.test/a\.js\?site=(?P<id>\w+)"],
            "endpoints": [{"host": "acme.test", "path": "/hit"}],
            "id_fields": ["site"],
            "event_fields": ["events.name"],
        }
    ]
}


def test_custom_provider_reaches_every_scanner():
    (acme,) = load_providers(json.dumps(CUSTOM))
    beacon = "https://in.acme.test/hit"
    assert other_tracking_vendor(beacon) is None
    registry.register(acme)
    try:
        (match,) = registry.match(beacon, '{"site":"s1","events":[{"name":"page_view"}]}')
        assert (match.account_ids, match.events, match.kind) == (
            ("s1",),
            ("page_view",),
            "page_view",
        )
        assert match.to_dict()["rule_version"] == "3"
        assert other_tracking_vendor(beacon) == "acme"
        assert _on_page('<script src="https://cdn.acme.test/a.js?site=s1"></script>') == {
            "acme": {"s1"}
        }
        assert any(r.vendor == "acme" for r in vendor_rules_from_registry())
        with pytest.raises(ValueError, match="already registered"):
            registry.register(acme)
    finally:
        registry.unregister("acme")
    assert vendor_rules_from_registry() == DEFAULT_VENDOR_RULES


def test_a_provider_can_override_a_method():
    class Upper(MartechProvider):
        def identify(self, request):
            return (request.query["k"].upper(),)

    own = ProviderRegistry(
        [Upper(id="u", name="U", category="analytics", beacons=(endpoint("u.test"),))]
    )
    assert own.match("https://u.test/?k=ab")[0].account_ids == ("AB",)
    assert own.html_pattern("html_markers").search("anything") is None


@pytest.mark.parametrize(
    "change, message",
    [
        ({"id": ""}, "id must be"),
        ({"purpose": "spying"}, "purpose must be"),
        ({"scripts": ["("]}, "invalid pattern"),
        ({"scripts": "x"}, "list of non-empty strings"),
        ({"endpoints": None}, "endpoints must be a list"),
        ({"endpoints": [{"path": "/x"}]}, "need a host"),
        ({"endpoints": [{"host": "a.test", "confidence": "sure"}]}, "confidence"),
        ({"scripts": [], "endpoints": []}, "to be detected by"),
        ({"regex": "x"}, "unknown fields"),
    ],
)
def test_bad_definitions_are_refused(change, message):
    with pytest.raises(ValueError, match=message):
        load_providers({"providers": [{**CUSTOM["providers"][0], **change}]})


def test_rule_confidence_is_checked():
    with pytest.raises(ValueError, match="confidence"):
        Rule("x", "certain")


# -- scan-tags, end to end ---------------------------------------------------


def test_scan_tags_reports_iframes_network_and_custom_providers(tmp_path, monkeypatch):
    from pytagmanager.observability.session import ObservationSession

    pages = {
        "https://shop.test/": "<html><head><script src='https://shop.test/x/k.js?id=GTM-FIRST11'></script>"
        "<script>fetch('https://in.acme.test/hit?site=s9',{mode:'no-cors'});"
        "fetch('https://www.facebook.com/tr/?id=42&ev=PageView',{mode:'no-cors'}).catch(()=>{});</script>"
        "</head><body><iframe src='https://frame.test/'></iframe></body></html>",
        "https://frame.test/": "<html><script src='https://www.googletagmanager.com/gtm.js?id=GTM-FRAME22'>"
        "</script><script>new Image().src='https://ct.pinterest.com/v3/?tid=77&event=init';</script></html>",
    }

    def handle(route):
        url = route.request.url
        if "facebook" in url:
            route.abort("blockedbyclient")
        elif url in pages:
            route.fulfill(status=200, content_type="text/html", body=pages[url])
        else:
            route.fulfill(status=200, content_type="text/javascript", body="")

    enter = ObservationSession.__enter__

    def entered(self):
        session = enter(self)
        session.add_route("**/*", handle)
        return session

    monkeypatch.setattr(ObservationSession, "__enter__", entered)
    config = tmp_path / "providers.json"
    config.write_text(json.dumps(CUSTOM), encoding="utf-8")
    out = tmp_path / "scan.json"
    result = CliRunner().invoke(
        main,
        [
            "--providers",
            str(config),
            "scan-tags",
            "https://shop.test/",
            "--format",
            "json",
            "--output",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(out.read_text(encoding="utf-8"))
    assert {c["container_id"]: c["load_mechanism"] for c in report["gtm_containers"]} == {
        "GTM-FIRST11": "script_tag",
        "GTM-FRAME22": "network_request",
    }
    network = {m["provider"]: (m["account_ids"], m["failed"]) for m in report["network"]}
    assert network == {
        "acme": (["s9"], False),
        "pinterest": (["77"], False),
        "meta": (["42"], True),
    }
    assert "acme" not in {p.id for p in registry}  # only for that command


def test_a_bad_providers_file_is_a_usage_error(tmp_path):
    config = tmp_path / "providers.json"
    config.write_text("{", encoding="utf-8")
    result = CliRunner().invoke(
        main, ["--providers", str(config), "scan-tags", "https://shop.test/"]
    )
    assert result.exit_code == 2 and "--providers" in result.output
