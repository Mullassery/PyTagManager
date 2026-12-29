"""Tag timeline analyzers and the unified site audit report, without a
browser (the timeline is built by hand) or the network."""

from __future__ import annotations

from types import SimpleNamespace

from pytagmanager import site_audit
from pytagmanager.runtime import tag_timeline as tt
from pytagmanager.runtime.tag_timeline import PageCapture, TimelineEntry


def ga4(t, event, via="direct", tid="G-AAA", **params):
    hit = tt.parse_hit(
        f"https://region1.google-analytics.com/g/collect?v=2&tid={tid}&en={event}", None
    )[0]
    hit["params"].update(params)
    hit["via"] = via
    return TimelineEntry(t, "ga4", hit)


def push(t, value):
    return TimelineEntry(t, "datalayer", {"value": value})


def test_parse_hit_batches_paths_and_skips_signals():
    url = "https://www.google-analytics.com/g/collect?v=2&tid=G-AAA&cid=1"
    hits = tt.parse_hit(url, "en=page_view&dl=x\nen=purchase&ep.transaction_id=T1")
    assert [(h["event"], h["via"]) for h in hits] == [
        ("page_view", "direct"),
        ("purchase", "direct"),
    ]
    assert hits[1]["params"]["ep.transaction_id"] == "T1" and hits[1]["params"]["cid"] == "1"
    via = tt.parse_hit("https://sgtm.shop.test/g/collect?v=2&tid=G-AAA&en=page_view", None)
    assert via[0]["via"] == "sgtm.shop.test"
    assert tt.parse_hit("https://stats.g.doubleclick.net/g/collect?v=2&tid=G-AAA", None) == []
    meta = tt.parse_hit("https://www.facebook.com/tr/?id=123456&ev=Purchase&eid=e1", None)
    assert meta[0]["tag_id"] == "meta:123456" and meta[0]["params"]["eid"] == "e1"


def test_read_before_set_from_datalayer_and_storage():
    entries = [
        ga4(1000, "purchase", **{"ep.transaction_id": "", "cu": "undefined", "uid": "(not set)"}),
        push(1250, {"event": "purchase", "ecommerce": {"transaction_id": "T1", "currency": "USD"}}),
        TimelineEntry(1300, "cookie", {"key": "user_id", "length": 8}),
    ]
    findings = tt.check_order(entries)
    sources = {f.evidence["parameter"]: f.evidence["source"] for f in findings}
    assert sources == {
        "ep.transaction_id": "dataLayer.push (ecommerce.transaction_id)",
        "cu": "dataLayer.push (ecommerce.currency)",
        "uid": "cookie 'user_id'",
    }
    assert all(f.rule == "order.read_before_set" for f in findings)
    assert "250 ms later" in next(f.message for f in findings if "transaction_id" in f.message)
    # A value that was there in time is not a finding.
    assert (
        tt.check_order(
            [ga4(1, "purchase", **{"ep.transaction_id": "T1"}), push(2, {"transaction_id": "T1"})]
        )
        == []
    )


def test_duplicates():
    same = {"ep.transaction_id": "T1", "epn.value": "10"}
    entries = [
        ga4(1, "purchase", _s="1", **same),
        ga4(2, "purchase", _s="2", **same),  # only hit-level params differ
        ga4(3, "purchase", **{"ep.transaction_id": "T1", "epn.value": "12"}),
        ga4(4, "page_view"),
        ga4(5, "page_view", tid="G-BBB"),  # another property: not a duplicate
    ]
    rules = sorted((f.rule, f.severity) for f in tt.check_duplicates(entries))
    assert rules == [
        ("duplicate.event_sent_twice", "high"),
        ("duplicate.transaction_id_reused", "high"),
    ]


def test_client_tags_from_timeline_leave_server_routed_hits_out():
    entries = [
        ga4(1, "page_view"),
        ga4(2, "purchase"),
        ga4(3, "purchase", via="sgtm.shop.test", tid="G-SRV"),
    ]
    tags = tt.client_tags_from_timeline(entries)
    assert [(t["tag_id"], t["events"]) for t in tags["tags"]] == [
        ("ga4:G-AAA", ["page_view", "purchase"])
    ]


SERVER = {
    "schema": "pytagshield.destinations.v1",
    "destinations": [
        {
            "name": "GA4 server",
            "type": "ga4",
            "enabled": True,
            "tag_ids": ["ga4:G-AAA"],
            "events": ["*"],
            "source": "sgtm",
        }
    ],
}


def _fake_capture(monkeypatch, entries_by_url):
    monkeypatch.setattr(
        tt,
        "capture_pages",
        lambda urls, **kw: [
            PageCapture(u, u, 200, "<html></html>", tuple(entries_by_url.get(u, ()))) for u in urls
        ],
    )


def test_unified_report_and_rerun(monkeypatch):
    page = "https://shop.test/product/shoe"
    _fake_capture(
        monkeypatch,
        {
            page: [
                ga4(1, "begin_checkout", **{"ep.transaction_id": ""}),
                push(5, {"transaction_id": "T1"}),
            ]
        },
    )
    first = site_audit.run_site_audit(
        "https://shop.test/",
        urls=[page],
        server_tags=SERVER,
        seo=False,
        security=False,
        consent=False,
        funnel=False,
    )
    assert first["schema"] == "pytagmanager.site_audit.v1"
    assert list(first["stages"]) == [
        "urls",
        "content",
        "browser",
        "funnel",
        "server",
        "security",
        "performance",
        "seo",
    ]
    assert first["stages"]["content"]["status"] == "skipped"
    assert first["stages"]["performance"]["status"] == "skipped"
    rules = [
        (f["stage"], f["rule"], f["severity"]) for f in first["findings"] if f["severity"] == "high"
    ]
    assert rules == [
        ("browser", "order.read_before_set", "high"),
        ("server", "overlap.double_count", "high"),
    ]
    assert {"stage", "rule", "severity", "url", "tag_id", "message", "fix", "evidence"} <= set(
        first["findings"][0]
    )
    md = site_audit.render_markdown(first)
    assert "Server-side tagging (PyTagShield) | ran" in md and "`order.read_before_set`" in md
    assert site_audit.exit_code(first, "high") == 1 and site_audit.exit_code(first, None) == 0

    # The order bug is fixed; the double count is still there.
    _fake_capture(
        monkeypatch,
        {
            page: [
                push(1, {"transaction_id": "T1"}),
                ga4(5, "begin_checkout", **{"ep.transaction_id": "T1"}),
            ]
        },
    )
    second = site_audit.run_site_audit(
        "https://shop.test/",
        urls=[page],
        server_tags=SERVER,
        previous=first,
        seo=False,
        security=False,
    )
    assert [
        (f["rule"], f["since_last_audit"]) for f in second["findings"] if f["stage"] == "server"
    ] == [("overlap.double_count", "still_open")]
    assert [f["rule"] for f in second["resolved"]] == ["order.read_before_set"]
    assert "**1 fixed**" in site_audit.render_markdown(second)


def test_lighthouse_reruns_and_flags_regressions(monkeypatch):
    from pytagmanager.audit import lighthouse

    _fake_capture(monkeypatch, {})
    scores = iter([0.9, 0.7])

    def fake_ci(url, **kw):
        perf = next(scores)
        dist = lambda v: SimpleNamespace(median=v)  # noqa: E731
        return SimpleNamespace(
            status="ok",
            confidence="low",
            completed_runs=kw["runs"],
            insufficient_data=False,
            categories={"performance": dist(perf)},
            metrics={
                "lcp_ms": dist(2000 if perf > 0.8 else 3000),
                "tbt_ms": dist(100),
                "cls": dist(0.01),
            },
            budget_results=[
                SimpleNamespace(
                    passed=perf > 0.8,
                    key="performance",
                    observed=perf,
                    limit=0.8,
                    reason="",
                    to_dict=lambda: {},
                )
            ],
        )

    monkeypatch.setattr(lighthouse, "run_lighthouse_ci", fake_ci)
    first = site_audit.run_site_audit(
        "https://shop.test/",
        urls=["https://shop.test/"],
        lighthouse={"runs": 2},
        seo=False,
        security=False,
    )
    assert first["stages"]["performance"]["pages"][0]["categories"] == {"performance": 0.9}
    second = site_audit.run_site_audit(
        "https://shop.test/",
        urls=["https://shop.test/"],
        lighthouse={"runs": 2},
        previous=first,
        seo=False,
        security=False,
    )
    rules = sorted(f["rule"] for f in second["findings"] if f["stage"] == "performance")
    assert rules == ["lighthouse.budget_failed", "lighthouse.regressed"]
    regressed = next(f for f in second["findings"] if f["rule"] == "lighthouse.regressed")
    assert (
        "performance score 0.9 -> 0.7" in regressed["message"]
        and "lcp_ms 2000 -> 3000" in regressed["message"]
    )
    assert "0.7 (0.9)" in site_audit.render_markdown(second)


def test_missing_lighthouse_is_a_skipped_stage(monkeypatch):
    from pytagmanager.audit import lighthouse

    _fake_capture(monkeypatch, {})

    def unavailable(url, **kw):
        raise lighthouse.LighthouseUnavailable("Lighthouse CLI not found")

    monkeypatch.setattr(lighthouse, "run_lighthouse_ci", unavailable)
    report = site_audit.run_site_audit(
        "https://shop.test/", urls=["https://shop.test/"], lighthouse={"runs": 1}
    )
    assert report["stages"]["performance"] == {
        "status": "skipped",
        "reason": "Lighthouse CLI not found",
    }


def test_datalayer_push_logged_once_when_gtm_replaces_push():
    """GTM swaps dataLayer.push for its own function, which calls the push it
    read before: each push must be logged once, and nothing may recurse."""
    import pytest

    sync_api = pytest.importorskip("playwright.sync_api")
    html = """<script>
      window.dataLayer = window.dataLayer || [];
      dataLayer.push({event: 'gtm.js'});
      // What GTM does: keep the current push, install its own on top.
      var saved = dataLayer.push;
      dataLayer.push = function () { var r = saved.apply(dataLayer, arguments); return r; };
      dataLayer.push({event: 'add_to_cart'});
      dataLayer.push({event: 'purchase'});
    </script>"""
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as exc:  # only a missing browser skips the test
            pytest.skip(f"no browser: {exc}")
        page = browser.new_page()
        page.add_init_script(tt._INIT_SCRIPT)
        page.route("**/*", lambda r: r.fulfill(body=html, content_type="text/html"))
        page.goto("https://shop.test/")
        events = page.evaluate(
            "window.__ptmTimeline.filter(e => e.kind === 'datalayer').map(e => e.value.event)"
        )
        length = page.evaluate("window.dataLayer.length")
        browser.close()
    assert events == ["gtm.js", "add_to_cart", "purchase"]
    assert length == 3
