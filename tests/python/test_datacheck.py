"""Tracking-data accuracy checks (pytagmanager.datacheck).

The comparison logic is tested without QuillSift. The end-to-end test runs
the real QuillSift against a fake Ollama endpoint and is skipped when
QuillSift (with extract_html) is not installed, so PyTagManager's own test
run does not depend on it.
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pytagmanager import datacheck
from pytagmanager.datacheck import (
    GA4_ECOMMERCE_FIELDS,
    DataField,
    compare,
    datalayer_value,
    page_schema,
    values_match,
)

VIEW_ITEM = {
    "event": "view_item",
    "ecommerce": {
        "currency": "usd",
        "value": 10,
        "items": [{"item_id": "SKU-1", "item_name": "Widget", "price": 10}],
    },
}


def test_latest_push_wins_and_resets_count_as_not_sent():
    layer = [
        {"gtm.start": 1, "event": "gtm.js"},
        ["config", "G-1"],  # gtag() pushes are argument lists, not dicts
        {"event": "view_item", "ecommerce": {"value": 5}},
        VIEW_ITEM,
    ]
    assert datalayer_value(layer, "ecommerce.value") == (10, "view_item")
    assert datalayer_value(layer, "ecommerce.items.0.item_id") == ("SKU-1", "view_item")
    assert datalayer_value(layer, "ecommerce.items.3.item_id")[0] is datacheck._MISSING
    assert (
        datalayer_value(layer + [{"ecommerce": None}], "ecommerce.value")[0] is datacheck._MISSING
    )
    assert datalayer_value(None, "ecommerce.value")[0] is datacheck._MISSING


def test_values_match_by_kind():
    assert values_match("number", 10, 10.004)
    assert values_match("number", "1,299.00", 1299)
    assert not values_match("number", 10, 12)
    assert not values_match("number", "n/a", 10)
    assert values_match("currency", "usd", "USD")
    assert values_match("name", "Widget", "Acme Widget, blue")
    assert not values_match("name", "Widget", "Gadget")
    assert values_match("id", " SKU-1 ", "sku-1")


def test_compare_reports_each_status():
    shown = {"currency": "USD", "value": 12.0, "item_id": None, "item_name": "Widget", "price": 12}
    checks, event = compare(GA4_ECOMMERCE_FIELDS, [VIEW_ITEM], shown)
    assert event == "view_item"
    status = {c.name: c.status for c in checks}
    assert status == {
        "currency": "match",
        "value": "mismatch",
        "item_id": "not_on_page",
        "item_name": "match",
        "price": "mismatch",
    }
    price = next(c for c in checks if c.name == "price")
    assert (price.datalayer_value, price.page_value) == (10, 12)
    assert "sends price = 10" in price.explanation and "shows 12" in price.explanation

    checks, _ = compare(GA4_ECOMMERCE_FIELDS, [{"event": "page_view"}], {"price": 9.5})
    assert [(c.name, c.status) for c in checks] == [("price", "not_tracked")]
    assert compare(GA4_ECOMMERCE_FIELDS, [], {}) == ((), None), "no ecommerce, no checks"


def test_page_schema_allows_null_for_values_not_shown():
    schema = page_schema(GA4_ECOMMERCE_FIELDS)
    assert schema["required"] == [f.name for f in GA4_ECOMMERCE_FIELDS]
    assert schema["properties"]["price"]["type"] == ["number", "null"]
    assert schema["properties"]["item_id"]["type"] == ["string", "null"]
    assert schema["additionalProperties"] is False


def test_missing_quillsift_is_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "quillsift", None)
    with pytest.raises(RuntimeError, match=r"pytagmanager\[quillsift\]"):
        datacheck.check_page_data("<html></html>", "https://e.test/", [], model="m")


def test_rendered_crawl_runs_the_check_per_page_and_isolates_failures(monkeypatch):
    from types import SimpleNamespace

    from pytagmanager.discovery import crawl as crawl_module
    from pytagmanager.runtime import renderer, sniffer

    monkeypatch.setattr(datacheck, "_quillsift", lambda: object())
    monkeypatch.setattr(
        crawl_module,
        "crawl_site",
        lambda *a, **k: [
            SimpleNamespace(url="https://e.test/a"),
            SimpleNamespace(url="https://e.test/b"),
        ],
    )
    monkeypatch.setattr(
        renderer,
        "render_page",
        lambda url, **k: SimpleNamespace(
            url=url,
            status=200,
            html="<html><body>x</body></html>",
            console_logs=(),
            network_requests=(),
        ),
    )
    monkeypatch.setattr(
        sniffer, "sniff_page", lambda url, **k: SimpleNamespace(data_layer=[VIEW_ITEM], vendors=())
    )
    seen = []

    def fake_check(html, url, data_layer, **kwargs):
        seen.append((url, data_layer, kwargs))
        if url.endswith("/b"):
            raise ValueError("model said no")
        return "result-a"

    monkeypatch.setattr(datacheck, "check_page_data", fake_check)
    pages = crawl_module.crawl_site_rendered(
        "https://e.test/", data_check={"model": "m", "cache": "/tmp/x"}
    )
    assert [p.data_check for p in pages] == ["result-a", None]
    assert pages[1].data_check_error == "ValueError: model said no"
    assert seen[0][1] == [VIEW_ITEM] and seen[0][2] == {"model": "m", "cache": "/tmp/x"}
    with pytest.raises(ValueError, match="model"):
        crawl_module.crawl_site_rendered("https://e.test/", data_check={})

    plain = crawl_module.crawl_site_rendered("https://e.test/")
    assert all(p.data_check is None and p.data_check_error is None for p in plain), "off by default"


class _FakeOllama(BaseHTTPRequestHandler):
    calls = 0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).calls += 1
        text = body["messages"][-1]["content"]
        price = 12 if "$12" in text else 10
        reply = {
            "currency": "USD",
            "value": price,
            "item_id": None,
            "item_name": "Widget",
            "price": price,
        }
        out = json.dumps({"message": {"role": "assistant", "content": json.dumps(reply)}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


def test_end_to_end_with_quillsift(tmp_path):
    quillsift = pytest.importorskip("quillsift")
    if not hasattr(quillsift, "extract_html"):
        pytest.skip("QuillSift without extract_html")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        options = dict(
            model="fake",
            provider="ollama",
            base_url=f"http://127.0.0.1:{server.server_address[1]}",
            allow_private=True,
            cache=tmp_path / "checks",
        )
        page = (
            "<html><body><h1>Widget</h1><p>Price: $12.00</p>"
            "<p>In stock and ready to ship from our warehouse today.</p></body></html>"
        )
        result = datacheck.check_page_data(page, "https://shop.test/widget", [VIEW_ITEM], **options)
        assert result.event == "view_item"
        assert {c.name for c in result.mismatches} == {"value", "price"}
        assert not result.ok
        assert result.extraction["model"] == "fake" and not result.extraction.get("reused")

        again = datacheck.check_page_data(page, "https://shop.test/widget", [VIEW_ITEM], **options)
        assert again.checks == result.checks
        assert again.extraction["reused"] is True
        assert _FakeOllama.calls == 1, "an unchanged page does not reach the model again"
        assert result.to_dict()["checks"][0]["name"] == "currency"

        fixed = page.replace("$12.00", "$10.00")
        assert datacheck.check_page_data(
            fixed, "https://shop.test/widget", [VIEW_ITEM], **options
        ).ok
    finally:
        server.shutdown()


def test_custom_fields():
    fields = (DataField("plan", "plan.name", "the subscription plan name", "name"),)
    checks, _ = compare(fields, [{"plan": {"name": "Pro"}}], {"plan": "Pro plan"})
    assert [c.status for c in checks] == ["match"]
