"""Order pages, viewports/interactions, passive security, SEO and the URL
inventory: each check fires on a planted problem and stays quiet otherwise."""

from __future__ import annotations

from types import SimpleNamespace

from pytagmanager.discovery import url_inventory
from pytagmanager.runtime import interaction_probe, security_scan, seo_scan
from pytagmanager.runtime import tag_timeline as tt
from pytagmanager.runtime.tag_timeline import TimelineEntry


def ga4(t, event, **params):
    hit = tt.parse_hit(
        f"https://www.google-analytics.com/g/collect?v=2&tid=G-AAA&en={event}", None
    )[0]
    hit["params"].update(params)
    return TimelineEntry(t, "ga4", hit)


FULL = {"ep.transaction_id": "T1", "epn.value": "10", "cu": "USD", "pr1": "idSKU1~nmShoe"}


def test_order_page_kind():
    assert tt.order_page_kind("https://s.test/checkout/thank-you") == "confirmation"
    assert tt.order_page_kind("https://s.test/order/12", "Order confirmed") == "confirmation"
    assert tt.order_page_kind("https://s.test/cart") == "order"
    assert tt.order_page_kind("https://s.test/shoes") is None


def test_order_page_checks():
    rules = lambda fs: sorted(f.rule for f in fs)  # noqa: E731
    assert rules(tt.check_order_page([ga4(1, "page_view")], kind="confirmation")) == [
        "order.purchase_missing"
    ]
    assert rules(tt.check_order_page([ga4(1, "purchase", **FULL)], kind="confirmation")) == []
    incomplete = tt.check_order_page(
        [ga4(1, "purchase", **{"ep.transaction_id": "T1"})], kind="confirmation"
    )
    assert incomplete[0].evidence["missing"] == ["value", "currency", "items"]
    resent = tt.check_order_page(
        [ga4(1, "purchase", **FULL)],
        kind="confirmation",
        reload_entries=[ga4(9, "purchase", **FULL)],
    )
    assert rules(resent) == ["order.purchase_on_reload"] and "T1" in resent[0].message
    assert rules(tt.check_order_page([ga4(1, "purchase", **FULL)], kind=None)) == [
        "order.purchase_outside_order_page"
    ]


def el(text, visible=True, covered=False, selector=None, shadow=False):
    return {
        "probe": 0,
        "tag": "button",
        "text": text,
        "visible": visible,
        "covered": covered,
        "covered_by": "div#cookie-banner" if covered else None,
        "in_shadow_dom": shadow,
        "stable_selector": selector,
        "tracking_attribute": False,
        "safe_to_click": True,
    }


def test_viewport_comparison():
    probes = {
        "desktop": {
            "elements": [el("Add to cart", selector="#add"), el("Sign up", selector="#su")]
        },
        "mobile": {
            "elements": [
                el("Add to cart", selector="#add", visible=False),
                el("Sign up", selector="#su", covered=True),
            ],
            "cross_origin_iframes": 1,
        },
    }
    tags = {"desktop": ["ga4:G-AAA", "meta:1"], "mobile": ["ga4:G-AAA"]}
    clicks = {
        "desktop": {"#su": {"clicked": True, "datalayer_pushes": 1, "hits": 1}},
        "mobile": {"#su": {"clicked": True, "datalayer_pushes": 0, "hits": 0}},
    }
    found = {
        (f["rule"], f["severity"])
        for f in interaction_probe.compare_viewports("https://s.test/", probes, tags, clicks)
    }
    assert found == {
        ("viewport.tag_missing", "medium"),
        ("interaction.hidden_at_viewport", "medium"),
        ("interaction.covered", "medium"),
        ("interaction.cross_origin_iframe", "info"),
        ("interaction.tracked_at_some_viewports", "high"),
    }
    quiet = {
        "desktop": {"elements": [el("Buy", selector="#b")]},
        "mobile": {"elements": [el("Buy", selector="#b")]},
    }
    assert (
        interaction_probe.compare_viewports(
            "https://s.test/", quiet, {"desktop": ["x"], "mobile": ["x"]}
        )
        == []
    )
    unstable = interaction_probe.compare_viewports(
        "https://s.test/", {"desktop": {"elements": [el("Buy", shadow=True)]}}, {}
    )
    assert {f["rule"] for f in unstable} == {
        "interaction.in_shadow_dom",
        "interaction.unstable_selector",
    }


def test_security_scan_is_passive_and_finds_gaps():
    html = """<form method=get action=/search><input name=email type=email><input name=q></form>
              <form method=post action=http://forms.other.test/x><input type=password name=pw></form>"""
    hits = [
        {
            "tag_id": "ga4:G-AAA",
            "event": "page_view",
            "params": {"dl": "https://s.test/?email=a@b.example"},
        }
    ]
    found = security_scan.scan(
        "https://s.test/",
        html,
        document_headers={"content-type": "text/html"},
        responses=[
            {
                "url": "https://s.test/api/me",
                "headers": {
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Credentials": "true",
                },
            }
        ],
        set_cookies=["sid=1; Path=/"],
        requests=["http://cdn.s.test/a.js"],
        hits=hits,
    )
    assert {f["rule"] for f in found} == {
        "security.form_get_sensitive",
        "security.form_insecure",
        "privacy.pii_in_hit",
        "security.missing_csp",
        "security.missing_frame_protection",
        "security.missing_hsts",
        "security.cookie_flags",
        "security.cors_credentials_wildcard",
        "security.mixed_content",
    }
    safe = security_scan.scan(
        "https://s.test/",
        "<form method=post action=/login><input type=password name=pw></form>",
        document_headers={
            "content-security-policy": "default-src 'self'; frame-ancestors 'none'",
            "strict-transport-security": "max-age=31536000",
        },
        set_cookies=["sid=1; Secure; HttpOnly; SameSite=Lax"],
    )
    assert safe == []
    # A card number needs a valid checksum; an order id of 16 digits is not one.
    card = [
        {
            "tag_id": "ga4:G-AAA",
            "event": "purchase",
            "params": {"ep.note": "4111 1111 1111 1111", "_p": "4111111111111111"},
        }
    ]
    order = [
        {
            "tag_id": "ga4:G-AAA",
            "event": "purchase",
            "params": {"ep.transaction_id": "1234567890123456", "_p": "4111111111111111"},
        }
    ]
    assert [
        f["evidence"]["kind"] for f in security_scan.scan("https://s.test/", "", hits=card)
    ] == ["card number"]
    assert security_scan.scan("https://s.test/", "", hits=order) == []


PAGE = """<html lang=en><head><title>{t}</title><meta name=description content="{t} page">
<link rel=canonical href="{u}"></head><body><main><h1>{t}</h1><p>{body}</p><img src=a.png></main></body></html>"""


def fake_parse_html(html, *, base_url, format, content):
    import re

    text = re.sub(r"<[^>]+>", " ", html.split("<main>")[1].split("</main>")[0])
    return {"text": text, "markdown": "![](a.png)", "images": ["a.png"], "metadata": {}}


def test_seo_uses_quillsift_content_parse():
    words = " ".join(f"word{i}" for i in range(300))
    pages = [
        {
            "url": "https://s.test/a",
            "html": PAGE.format(t="Same", u="https://s.test/a", body=words),
        },
        {
            "url": "https://s.test/b",
            "html": PAGE.format(t="Same", u="https://s.test/b", body=words),
        },
        {
            "url": "https://s.test/c",
            "html": PAGE.format(t="Short", u="https://s.test/c", body="only a few words"),
        },
    ]
    rules = sorted({f["rule"] for f in seo_scan.scan(pages, parse_html=fake_parse_html)})
    assert rules == [
        "seo.duplicate_content",
        "seo.duplicate_description",
        "seo.duplicate_title",
        "seo.images_without_alt",
        "seo.thin_content",
    ]
    head_only = {f["rule"] for f in seo_scan.scan(pages, parse_html=None)}
    assert "seo.thin_content" not in head_only and "seo.duplicate_content" not in head_only
    missing = {
        f["rule"]
        for f in seo_scan.scan(
            [{"url": "https://s.test/x", "html": "<html><body>x</body></html>"}], parse_html=None
        )
    }
    assert {
        "seo.missing_title",
        "seo.missing_description",
        "seo.missing_h1",
        "seo.missing_canonical",
        "seo.missing_lang",
    } <= missing


def node(href):
    return SimpleNamespace(tag="a", attributes={"href": href})


def test_url_inventory_finds_subdomains_and_unlisted_pages():
    pages = [
        SimpleNamespace(
            url="https://www.shop.test/",
            graph=SimpleNamespace(
                nodes=[
                    node("/promo"),
                    node("https://checkout.shop.test/cart"),
                    node("https://blog.shop.test/"),
                    node("https://other.example/"),
                    node("mailto:x@y.z"),
                    node("/logo.png"),
                ]
            ),
        ),
        SimpleNamespace(url="https://www.shop.test/promo", graph=SimpleNamespace(nodes=[])),
    ]
    links = url_inventory.links_from_pages(pages)
    assert "https://www.shop.test/logo.png" not in links
    summary, findings = url_inventory.inventory(
        "https://www.shop.test/",
        ["https://www.shop.test/", "https://www.shop.test/promo"],
        links,
        ["https://www.shop.test/", "https://www.shop.test/old", "https://blog.shop.test/"],
        crawl_capped=False,
    )
    by_rule = {}
    for f in findings:
        by_rule.setdefault(f["rule"], []).append(f)
    assert [f["evidence"]["subdomain"] for f in by_rule["urls.subdomain_discovered"]] == [
        "checkout.shop.test"
    ]
    assert by_rule["urls.not_in_sitemap"][0]["evidence"]["pages"] == ["https://www.shop.test/promo"]
    assert by_rule["urls.sitemap_not_linked"][0]["evidence"]["pages"] == [
        "https://www.shop.test/old"
    ]
    assert summary["subdomains_linked"] == ["blog.shop.test", "checkout.shop.test"]
    _, none = url_inventory.inventory("https://www.shop.test/", [], {}, None, crawl_capped=True)
    assert [f["rule"] for f in none] == ["urls.sitemap_missing"]
    assert url_inventory.registrable_domain("a.b.shop.co.uk") == "shop.co.uk"
