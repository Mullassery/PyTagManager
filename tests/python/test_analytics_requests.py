"""What counts as a GA4 hit, a delivered hit, a duplicate and a lost or
changed parameter. The browser tests run real Chromium against inline pages;
only the vendors' endpoints are answered locally."""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner
from pytagmanager.cli import main
from pytagmanager.correlation.journey import correlate_events
from pytagmanager.diagnostics.rules import DiagnosticContext, diagnose_journey
from pytagmanager.observability.analytics_requests import (
    other_tracking_vendor,
    parse_request_hits,
    request_failure,
    same_value,
)
from pytagmanager.observability.events import TrackingEvent
from pytagmanager.observability.scenario import ActionStep, Scenario
from pytagmanager.observability.session import ObservationSession
from pytagmanager.runtime import funnel, tag_timeline

PAGE = "https://shop.test/"
GA4 = "https://region1.google-analytics.com/g/collect?v=2&tid=G-ABC123XYZ9&cid=1"
ADOBE = "https://shop.sc.omtrdc.net/b/ss/rs/1/JS-2.2/s1?AQB=1&events=scAdd"
PUSH = "dataLayer.push({event:'add_to_cart',currency:'USD',value:5,items:[{item_id:'1'}]});"
GTM_PUSH = (
    "dataLayer.push({event:'add_to_cart',ecommerce:"
    "{currency:'USD',value:5,items:[{item_id:'1'}]}});"
)
GOOD_HIT = f"new Image().src='{GA4}&en=add_to_cart&epn.value=5&cu=USD&pr1=id1';"


def _page(onclick: str) -> str:
    return (
        "<html><head><title>x</title><script>window.dataLayer=window.dataLayer||[]</script></head><body>"
        f'<button id="b" onclick="{onclick}">buy</button></body></html>'
    )


def _route(html: str, blocked: str | None = None, status: int = 204):
    def handle(route) -> None:
        url = route.request.url
        if url == PAGE:
            route.fulfill(status=200, content_type="text/html", body=html)
        elif blocked and blocked in url:
            route.abort("blockedbyclient")
        else:
            route.fulfill(status=status)

    return handle


def _diagnose(onclick: str, **route):
    with ObservationSession() as session:
        session.add_route("**/*", _route(_page(onclick), **route))
        session.load(PAGE)
        session.run_scenario(Scenario(name="s", steps=[ActionStep(action="click", selector="#b")]))
        session.wait(0.5)
        events, ga4_seen = session.events, session.ga4_seen
    (journey,) = correlate_events(events)
    assert journey.stage_present("datalayer")
    found = diagnose_journey(journey, DiagnosticContext(ga4_seen=ga4_seen))
    return {d.root_cause: d for d in found}, journey


# -- diagnose, in a real browser ---------------------------------------------


@pytest.mark.parametrize("push", [PUSH, GTM_PUSH], ids=["top_level", "ecommerce_object"])
def test_correct_ga4_event_has_no_findings(push):
    found, journey = _diagnose(push + GOOD_HIT)
    assert found == {}
    assert journey.stage_present("network")


def test_interaction_tracked_by_another_vendor_is_not_a_missing_ga4_request():
    found, _ = _diagnose(PUSH + f"new Image().src='{ADOBE}';")
    assert found == {}


def test_blocked_vendor_request_does_not_count_as_tracking():
    found, _ = _diagnose(PUSH + f"new Image().src='{ADOBE}';", blocked="omtrdc.net")
    assert found["missing_ga4_request"].confidence == "Possible"


def test_batched_post_body_is_read():
    body = "en=add_to_cart&epn.value=5&cu=USD&pr1=id1\\nen=select_item"
    found, journey = _diagnose(PUSH + f"navigator.sendBeacon('{GA4}','{body}');")
    (request,) = journey.events_of_type("network_request")
    assert [h["event"] for h in request.payload["hits"]] == ["add_to_cart", "select_item"]
    assert request.event_name == "add_to_cart"
    assert found == {}


def test_blocked_ga4_request_is_reported_as_failed():
    found, journey = _diagnose(PUSH + GOOD_HIT, blocked="google-analytics.com")
    assert set(found) == {"ga4_request_failed"}
    assert found["ga4_request_failed"].details["events"] == ["add_to_cart"]
    assert not journey.stage_present("network")


def test_ga4_request_answered_with_an_error_is_reported_as_failed():
    found, _ = _diagnose(PUSH + GOOD_HIT, status=503)
    assert found["ga4_request_failed"].details["errors"] == ["HTTP 503"]


def test_two_different_events_are_not_duplicates():
    found, _ = _diagnose(PUSH + GOOD_HIT + f"new Image().src='{GA4}&en=select_item';")
    assert found == {}


def test_changed_value_is_reported():
    found, _ = _diagnose(PUSH + GOOD_HIT.replace("epn.value=5", "epn.value=999"))
    assert set(found) == {"parameter_altered"}
    assert found["parameter_altered"].details["altered_parameters"] == {
        "value": {"pushed": 5, "sent": "999"}
    }


def test_dropped_parameter_is_still_reported():
    found, _ = _diagnose(PUSH + GOOD_HIT.replace("&cu=USD", ""))
    assert found["parameter_loss"].details["missing_parameters"] == ["currency"]


@pytest.mark.parametrize(
    ("vendor_url", "expected"), [(ADOBE, None), (None, "Possible"), (GA4 + "&en=x", "Confirmed")]
)
def test_diagnose_command_knows_whether_the_site_uses_ga4(
    monkeypatch, tmp_path, vendor_url, expected
):
    """The command passes on what the whole run saw: GA4 on page load makes
    GA4 expected after the click; another vendor's request does not."""
    ga4 = bool(vendor_url and vendor_url.startswith(GA4))
    send = f"new Image().src='{vendor_url}';" if vendor_url else ""
    html = _page(PUSH + ("" if ga4 else send))
    if ga4:
        html = html.replace("</body>", f"<script>{send}</script></body>")
    enter = ObservationSession.__enter__

    def routed(self):
        session = enter(self)
        session.add_route("**/*", _route(html))
        return session

    monkeypatch.setattr(ObservationSession, "__enter__", routed)
    scenario = tmp_path / "s.json"
    scenario.write_text(json.dumps({"name": "s", "steps": [{"action": "click", "selector": "#b"}]}))
    result = CliRunner().invoke(
        main,
        ["diagnose", PAGE, "--scenario", str(scenario), "--duration", "0.5", "--format", "json"],
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    text = result.stdout
    assert ("missing_ga4_request" in text) is (expected is not None)
    if expected:
        assert expected in text


# -- rules, on constructed journeys -------------------------------------------


def _request(query: str, **payload) -> TrackingEvent:
    url = f"{GA4}&{query}"
    return TrackingEvent.create(
        source="network",
        event_type="network_request",
        payload={"url": url, "hits": parse_request_hits(url), **payload},
        timestamp=2.0,
    )


def _rules(*requests: TrackingEvent):
    click = TrackingEvent.create(source="browser", event_type="click", selector="#b", timestamp=1.0)
    (journey,) = correlate_events([click, *requests])
    return {d.root_cause: d for d in diagnose_journey(journey, DiagnosticContext())}


def test_duplicate_confidence_depends_on_whether_the_hits_are_identical():
    same = _rules(_request("en=purchase&_s=1"), _request("en=purchase&_s=2"))
    assert same["duplicate_analytics_request"].confidence == "Confirmed"
    differs = _rules(_request("en=view_promotion&ep.a=1"), _request("en=view_promotion&ep.a=2"))
    assert differs["duplicate_analytics_request"].confidence == "Possible"


def test_successful_retry_is_neither_lost_nor_duplicate():
    assert _rules(_request("en=purchase", failure="net::ERR_FAILED"), _request("en=purchase")) == {}


def test_aborted_beacon_is_not_reported_as_lost():
    event = _request("en=purchase", failure="net::ERR_ABORTED")
    assert request_failure(event) is None


def test_loaders_and_google_signals_copies_carry_no_hits():
    assert parse_request_hits("https://www.googletagmanager.com/gtm.js?id=GTM-ABC") == []
    assert parse_request_hits("https://www.googletagmanager.com/gtag/js?id=G-ABC") == []
    assert parse_request_hits("https://stats.g.doubleclick.net/g/collect?v=2&tid=G-ABC&en=x") == []


@pytest.mark.parametrize(
    ("url", "vendor"),
    [
        (ADOBE, "adobe"),
        ("https://metrics.shop.test/b/ss/rs/1/JS-2.2/s1", "adobe"),
        ("https://edge.adobedc.net/ee/irl1/v1/interact?configId=x", "adobe"),
        ("https://bat.bing.com/action/0?ti=1", "microsoft"),
        ("https://api.segment.io/v1/t", "segment"),
        ("https://static.hotjar.com/c/hotjar-1.js", None),
        ("https://www.clarity.ms/tag/abc", None),
        ("https://www.facebook.com/plugins/like.php", None),
        ("https://i.pinimg.com/a.jpg", None),
        (GA4, None),
        ("https://shop.test/api/cart", None),
    ],
)
def test_other_tracking_vendor(url, vendor):
    assert other_tracking_vendor(url) == vendor


def test_same_value_allows_ga4_formatting():
    assert same_value(19.9, "19.90")
    assert same_value(True, "true")
    assert same_value("x" * 150, "x" * 100)
    assert not same_value(5, "999")


# -- site-audit ---------------------------------------------------------------


def _untracked(*pages):
    return [
        f
        for f in tag_timeline.check_collection_gaps(pages)
        if f["rule"] == "collection.page_untracked"
    ]


def _site_page(name, requests=(), entries=(), failed=()):
    return {
        "url": PAGE + name,
        "type": None,
        "entries": list(entries),
        "requests": requests,
        "failed_hits": failed,
    }


def _ga4_entry():
    hit = tag_timeline.parse_hit(GA4 + "&en=page_view")[0]
    return tag_timeline.TimelineEntry(1, "ga4", hit)


def test_page_measured_by_another_vendor_is_not_untracked():
    assert _untracked(_site_page("a", (ADOBE,))) == []


def test_page_with_no_or_only_blocked_tracking_is_untracked():
    failed = ({"url": ADOBE[:200], "error": "blocked"},)
    assert len(_untracked(_site_page("a"))) == 1
    assert len(_untracked(_site_page("a", (ADOBE,), failed=failed))) == 1


def test_page_without_the_ga4_the_rest_of_the_site_has_is_untracked():
    (finding,) = _untracked(
        _site_page("a", entries=[_ga4_entry()]), _site_page("b", requests=(ADOBE,))
    )
    assert finding["url"] == PAGE + "b"
    assert "adobe" in finding["message"]


def test_funnel_measured_by_another_vendor_has_no_ga4_holes():
    def rules(*steps):
        return [f["rule"] for f in funnel.analyze_journey(steps)["findings"]]

    adobe = funnel.JourneyStep("home", PAGE, other_vendors=("adobe",))
    ga4 = funnel.JourneyStep("product", PAGE + "p", entries=[_ga4_entry()])
    assert "funnel.step_untracked" not in rules(adobe)
    assert "funnel.step_untracked" in rules(funnel.JourneyStep("home", PAGE))
    assert "funnel.step_untracked" in rules(adobe, ga4)
