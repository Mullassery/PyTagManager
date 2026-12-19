"""Red flags, trigger methods, the conversion flow, data quality, collection
gaps and rerun status: each check fires on a planted problem."""

from __future__ import annotations

from pytagmanager import site_audit
from pytagmanager.gtm import trigger_methods
from pytagmanager.runtime import funnel, red_flags
from pytagmanager.runtime import tag_timeline as tt
from pytagmanager.runtime.tag_timeline import PageCapture, TimelineEntry


def ga4(t, event, tid="G-AAA", **params):
    hit = tt.parse_hit(
        f"https://www.google-analytics.com/g/collect?v=2&tid={tid}&en={event}", None
    )[0]
    hit["params"].update(params)
    return TimelineEntry(t, "ga4", hit)


def push(t, value):
    return TimelineEntry(t, "datalayer", {"value": value})


def rules(findings):
    return sorted({f["rule"] if isinstance(f, dict) else f.rule for f in findings})


def test_red_flags():
    entries = [
        push(0, {"gtm.start": 1, "event": "gtm.js"}),
        ga4(10, "page_view", "G-AAA"),
        ga4(20, "page_view", "G-AAA"),
        ga4(30, "page_view", "G-BBB", **{"ep.plan": "undefined", "_dbg": "1"}),
        ga4(40, "TESTstreams", "G-BBB"),
        TimelineEntry(50, "datalayer_reset", {"lost": 4, "after_gtm_start": True}),
    ]
    requests = [
        "https://www.googletagmanager.com/gtm.js?id=GTM-ONE",
        "https://www.googletagmanager.com/gtm.js?id=GTM-ONE",
        "https://www.googletagmanager.com/gtag/js?id=G-AAA",
        "https://www.google-analytics.com/collect?v=1&tid=UA-1-1&t=pageview",
    ]
    found = red_flags.check(
        entries,
        requests,
        [
            {
                "url": "https://www.googletagmanager.com/gtm.js?id=GTM-TWO",
                "error": "net::ERR_BLOCKED",
            }
        ],
    )
    assert rules(found) == [
        "redflag.container_failed",
        "redflag.container_loaded_twice",
        "redflag.datalayer_overwritten",
        "redflag.debug_in_production",
        "redflag.gtag_and_gtm_same_id",
        "redflag.legacy_universal_analytics",
        "redflag.multiple_measurement_ids",
        "redflag.test_event_in_production",
        "redflag.undefined_values",
    ]
    multi = next(f for f in found if f["rule"] == "redflag.multiple_measurement_ids")
    # The data around the flag: which script loads each id, hits and events per id.
    assert multi["evidence"]["ids"]["ga4:G-AAA"]["loaded_by_gtag_js"] is True
    assert multi["evidence"]["ids"]["ga4:G-BBB"]["events"] == {"page_view": 1, "TESTstreams": 1}
    # One GA4 id with its Ads destination under one Google tag is normal.
    assert (
        red_flags.check(
            [ga4(1, "page_view")], ["https://www.googletagmanager.com/gtag/js?id=GT-XYZ"]
        )
        == []
    )


def _container():
    def f(var, op, value):
        return {
            "type": op,
            "parameter": [{"key": "arg0", "value": var}, {"key": "arg1", "value": value}],
        }

    return {
        "containerVersion": {
            "trigger": [
                {"triggerId": "1", "name": "All clicks", "type": "CLICK"},
                {
                    "triggerId": "2",
                    "name": "Buy button",
                    "type": "CLICK",
                    "filter": [
                        f("{{Click Element}}", "CSS_SELECTOR", "div.css-1x2y3z > span:nth-child(2)")
                    ],
                },
                {
                    "triggerId": "3",
                    "name": "Signup text",
                    "type": "LINK_CLICK",
                    "filter": [f("{{Click Text}}", "EQUALS", "Sign up")],
                },
                {
                    "triggerId": "4",
                    "name": "purchase event",
                    "type": "CUSTOM_EVENT",
                    "customEventFilter": [f("{{_event}}", "EQUALS", "purchase")],
                },
            ],
            "tag": [
                {
                    "name": "GA4 purchase",
                    "type": "gaawe",
                    "firingTriggerId": ["4"],
                    "parameter": [{"key": "eventName", "value": "purchase"}],
                },
                {
                    "name": "GA4 add_to_cart",
                    "type": "gaawe",
                    "firingTriggerId": ["2"],
                    "parameter": [{"key": "eventName", "value": "add_to_cart"}],
                },
                {"name": "Config", "type": "googtag", "firingTriggerId": ["2147479553"]},
            ],
            "variable": [{"name": "Price from page", "type": "d", "parameter": []}],
        }
    }


def test_trigger_methods():
    result = trigger_methods.classify(_container())
    methods = {m["method"]: m for m in result["methods"]}
    assert methods["dataLayer event"]["tags"] == 1
    assert methods["Page load"]["tags"] == 1
    assert methods["Button / element click (DOM)"]["bindings"] == ["CSS selector", "div/span"]
    assert rules(result["findings"]) == [
        "trigger.all_clicks",
        "trigger.css_fragile",
        "trigger.div_target",
        "trigger.dom_ecommerce",
        "trigger.dom_scraped_variable",
        "trigger.text_match",
    ]


def test_runtime_tagging_methods():
    entries = [
        push(1, {"event": "gtm.js"}),
        push(2, {"event": "gtm.click"}),
        push(3, {"event": "add_to_cart"}),
    ]
    assert tt.tagging_methods(entries) == {
        "Page load": 1,
        "Button / element click (DOM)": 1,
        "dataLayer event": 1,
    }


def step(name, url, *entries, error=None):
    return funnel.JourneyStep(name, url, "", list(entries), error)


def test_conversion_flow():
    item = "idSKU1~nmShoe~pr20"
    journey = [
        step("home", "https://shop.test/", ga4(1, "page_view", cid="1.1", sid="s1")),
        step(
            "product",
            "https://shop.test/product/shoe",
            ga4(2, "page_view", cid="1.1", sid="s1"),
            ga4(3, "view_item", cid="1.1", sid="s1", cu="USD", pr1=item),
        ),
        step(
            "checkout",
            "https://checkout.shop.test/",
            ga4(4, "page_view", cid="2.2", sid="s2"),
            ga4(5, "begin_checkout", cid="2.2", sid="s2", cu="EUR", pr1="idOTHER~nmShoe"),
        ),
        step(
            "confirmation",
            "https://checkout.shop.test/thank-you",
            ga4(6, "page_view", cid="2.2", sid="s3", dr="https://www.paypal.com/checkoutnow"),
        ),
    ]
    found = funnel.analyze_journey(journey)
    assert rules(found["findings"]) == [
        "funnel.client_id_changed",
        "funnel.cross_domain_without_linker",
        "funnel.currency_changed",
        "funnel.item_id_changed",
        "funnel.payment_referrer",
        "funnel.session_changed",
        "funnel.step_event_missing",
    ]
    assert [r["missing"] for r in found["steps"]] == [[], [], [], ["purchase"]]
    steps = funnel.discover_steps(
        "https://shop.test/",
        ["https://shop.test/", "https://shop.test/product/a", "https://shop.test/cart"],
        add_to_cart=True,
        confirmation_url="https://shop.test/thank-you",
    )
    assert [s["name"] for s in steps] == ["home", "product", "add_to_cart", "cart", "confirmation"]


def test_data_quality():
    entries = [
        ga4(0, "page_view", _et="900000", seg="1", dl="https://s.test/?sessionid=abc"),
        ga4(1000, "keepalive"),
        ga4(16000, "keepalive"),
        ga4(31000, "keepalive"),
        ga4(40000, "purchase", **{"epn.value": "1999", "pr1": "idA~prA19.99".replace("prA", "pr")}),
    ]
    assert rules(tt.check_data_quality(entries, observed_ms=5000)) == [
        "data.engaged_without_interaction",
        "data.engagement_time_outlier",
        "data.heartbeat",
        "data.high_cardinality_url",
        "data.value_outlier",
    ]
    assert tt.hit_volume_outliers({"a": 3, "b": 4, "c": 60}) == [("c", 60, 4)]


def test_collection_gaps():
    pages = [
        {
            "url": f"https://s.test/{i}",
            "type": None,
            "entries": [ga4(1, "page_view"), ga4(2, "page_view", tid="G-BBB")],
        }
        for i in range(3)
    ] + [
        {
            "url": "https://s.test/product/x",
            "type": "product",
            "entries": [ga4(1, "page_view"), ga4(2, "add_to_cart")],
            "failed_hits": [
                {
                    "url": "https://www.google-analytics.com/g/collect?v=2&tid=G-AAA&en=x",
                    "error": "blocked",
                }
            ],
        },
        {"url": "https://s.test/empty", "type": None, "entries": []},
    ]
    assert rules(tt.check_collection_gaps(pages)) == [
        "collection.event_missing_fields",
        "collection.expected_event_missing",
        "collection.hit_failed",
        "collection.page_untracked",
        "collection.tag_missing_on_page",
    ]


def test_rerun_reports_fixed_reopened_and_not_rechecked(monkeypatch):
    pages = {"https://s.test/a": [ga4(1, "page_view", **{"ep.x": "undefined"})]}

    def fake(urls, **kw):
        return [PageCapture(u, u, 200, "<html></html>", tuple(pages.get(u, ()))) for u in urls]

    monkeypatch.setattr(tt, "capture_pages", fake)
    opts = dict(seo=False, security=False, consent=False, funnel=False)
    first = site_audit.run_site_audit("https://s.test/", urls=["https://s.test/a"], **opts)
    assert "redflag.undefined_values" in rules(first["findings"])
    assert first["findings"][0]["issue_type"] in site_audit.ISSUE_TYPES

    pages["https://s.test/a"] = [ga4(1, "page_view", **{"ep.x": "ok"})]
    second = site_audit.run_site_audit(
        "https://s.test/", urls=["https://s.test/a"], previous=first, **opts
    )
    fixed = [f for f in second["resolved"] if f["rule"] == "redflag.undefined_values"]
    assert fixed[0]["status"] == "fixed" and second["summary"]["fixed"] >= 1
    assert "**Fixed**" in site_audit.render_markdown(second)

    pages["https://s.test/a"] = [ga4(1, "page_view", **{"ep.x": "undefined"})]
    third = site_audit.run_site_audit(
        "https://s.test/", urls=["https://s.test/a"], previous=second, **opts
    )
    assert (
        next(f for f in third["findings"] if f["rule"] == "redflag.undefined_values")[
            "since_last_audit"
        ]
        == "reopened"
    )

    other = site_audit.run_site_audit(
        "https://s.test/", urls=["https://s.test/b"], previous=third, **opts
    )
    gone = next(f for f in other["resolved"] if f["rule"] == "redflag.undefined_values")
    assert gone["status"] == "not_rechecked"
