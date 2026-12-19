"""Browser/server overlap: the same rules as PyTagShield, over the same
vectors (tests/python/fixtures/overlap-vectors.v1.json is a copy of
PyTagShield's tests/fixtures/overlap-vectors.v1.json)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pytagmanager.overlap import check, client_tags_from_container

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "overlap-vectors.v1.json").read_text())


@pytest.mark.parametrize("vector", VECTORS["vectors"], ids=lambda v: v["name"])
def test_shared_vectors(vector):
    got = [
        {"rule": f["rule"], "tag_id": f["tag_id"], "destination": f["destination"]}
        for f in check(vector["destinations"], vector["client_tags"])
    ]
    assert got == vector["expected"]


def test_wrong_schema():
    with pytest.raises(ValueError, match="schema"):
        check({"schema": "x"}, {"schema": "pytagmanager.client_tags.v1"})


def _p(key, value):
    return {"type": "TEMPLATE", "key": key, "value": value}


def test_client_tags_from_web_container():
    export = {
        "containerVersion": {
            "container": {"usageContext": ["WEB"]},
            "variable": [{"name": "GA4 ID", "type": "c", "parameter": [_p("value", "G-ABC123")]}],
            "tag": [
                {"name": "Google tag", "type": "googtag", "parameter": [_p("tagId", "{{GA4 ID}}")]},
                {
                    "name": "Purchase",
                    "type": "gaawe",
                    "parameter": [
                        _p("measurementIdOverride", "{{GA4 ID}}"),
                        _p("eventName", "purchase"),
                    ],
                },
                {
                    "name": "Via server",
                    "type": "googtag",
                    "parameter": [
                        _p("tagId", "G-SERVER1"),
                        {
                            "type": "LIST",
                            "key": "configSettingsTable",
                            "list": [
                                {
                                    "type": "MAP",
                                    "map": [
                                        _p("parameter", "server_container_url"),
                                        _p("parameterValue", "https://sgtm.shop.test"),
                                    ],
                                }
                            ],
                        },
                    ],
                },
                {
                    "name": "Paused",
                    "type": "googtag",
                    "paused": True,
                    "parameter": [_p("tagId", "G-PAUSED1")],
                },
                {
                    "name": "Meta pixel",
                    "type": "html",
                    "parameter": [
                        _p(
                            "html",
                            "<script>fbq('init','123456');fbq('track','Purchase',{},{eventID:'{{eid}}'});</script>",
                        )
                    ],
                },
            ],
        }
    }
    tags = {t["tag_id"]: t for t in client_tags_from_container(export)["tags"]}
    assert set(tags) == {"ga4:G-ABC123", "meta:123456"}, (
        "server-routed and paused tags are left out"
    )
    assert tags["ga4:G-ABC123"]["events"] == ["page_view", "purchase"]
    assert tags["meta:123456"]["events"] == ["Purchase"] and tags["meta:123456"]["sends_event_id"]

    with pytest.raises(ValueError, match="PyTagShield"):
        client_tags_from_container(
            {"containerVersion": {"container": {"usageContext": ["SERVER"]}}}
        )
