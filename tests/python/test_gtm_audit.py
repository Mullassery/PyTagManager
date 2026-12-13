"""Recheck the GTM audit against many varied, realistic tagging mistakes.

Two fixtures in the real GTM export shape back these tests:

* ``clean_container.json`` must produce zero findings (no false positives on
  built-in triggers, blocking triggers, nested parameters, shared IDs).
* ``misconfigured_container.json`` annotates each object's ``notes`` with
  ``expect: code + code``; every expected code must be reported for it.

``MUTATIONS`` then applies one mistake at a time to the clean container so a
regression in any single check is pinpointed.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner
from pytagmanager import cli
from pytagmanager.gtm import EXPLANATIONS, analyze_container
from pytagmanager.gtm.audit import CATEGORY_BY_CODE

FIXTURES = Path(__file__).parent / "fixtures" / "gtm"
NOW_MS = 1_765_000_000_000  # 2025-12-06, pinned for schedule checks


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _tag(doc: dict, tag_id: str) -> dict:
    return next(t for t in doc["containerVersion"]["tag"] if t["tagId"] == tag_id)


def _trigger(doc: dict, trigger_id: str) -> dict:
    return next(t for t in doc["containerVersion"]["trigger"] if t["triggerId"] == trigger_id)


def _var(doc: dict, variable_id: str) -> dict:
    return next(v for v in doc["containerVersion"]["variable"] if v["variableId"] == variable_id)


def _set_param(item: dict, key: str, value) -> None:
    for entry in item["parameter"]:
        if entry["key"] == key:
            entry["value"] = value
            return
    item["parameter"].append({"type": "TEMPLATE", "key": key, "value": value})


def _row(name: str, value: str) -> dict:
    return {
        "type": "MAP",
        "map": [
            {"type": "TEMPLATE", "key": "parameter", "value": name},
            {"type": "TEMPLATE", "key": "parameterValue", "value": value},
        ],
    }


def _event_rows(tag: dict) -> list:
    return next(p for p in tag["parameter"] if p["key"] == "eventSettingsTable")["list"]


def _html_tag(tag_id: str, name: str, html: str, trigger: str = "2147479553", **extra) -> dict:
    tag = {
        "tagId": tag_id,
        "name": name,
        "type": "html",
        "parameter": [{"type": "TEMPLATE", "key": "html", "value": html}],
        "firingTriggerId": [trigger],
    }
    tag.update(extra)
    return tag


def _codes(doc: dict) -> list[str]:
    return [f.code for f in analyze_container(doc, now_ms=NOW_MS)]


# ---------------------------------------------------------------------------
# Fixtures as a whole
# ---------------------------------------------------------------------------


def test_clean_realistic_container_has_no_findings():
    findings = analyze_container(_load("clean_container.json"), now_ms=NOW_MS)
    assert [f.to_dict() for f in findings] == []


def test_every_annotated_mistake_is_reported_for_its_object():
    doc = _load("misconfigured_container.json")
    findings = analyze_container(doc, now_ms=NOW_MS)
    by_object: dict[tuple[str, str], set[str]] = {}
    for finding in findings:
        for object_id in finding.object_ids:
            by_object.setdefault((finding.object_type, object_id), set()).add(finding.code)
    version = doc["containerVersion"]
    missing = []
    for kind, id_key in (("tag", "tagId"), ("trigger", "triggerId"), ("variable", "variableId")):
        for item in version[kind]:
            match = re.search(r"expect:\s*(.+)", item.get("notes", ""))
            if not match:
                continue
            for raw in match.group(1).split("+"):
                code = raw.strip().split(" ")[0]
                if code not in by_object.get((kind, item[id_key]), set()):
                    missing.append(f"{kind} {item['name']!r}: {code}")
    assert not missing, "undetected mistakes:\n" + "\n".join(missing)


def test_no_false_dangling_reference_for_builtin_triggers():
    codes = _codes(_load("misconfigured_container.json"))
    findings = analyze_container(_load("misconfigured_container.json"), now_ms=NOW_MS)
    dangling = [f for f in findings if f.code == "dangling_trigger_reference"]
    assert [f.object_name for f in dangling] == ["GA4 - file download"]
    assert "dangling_trigger_reference" in codes


def test_findings_are_sorted_most_severe_first():
    findings = analyze_container(_load("misconfigured_container.json"), now_ms=NOW_MS)
    order = ["critical", "high", "medium", "low", "informational"]
    ranks = [order.index(f.severity) for f in findings]
    assert ranks == sorted(ranks)


def test_every_finding_carries_a_plain_language_explanation():
    findings = analyze_container(_load("misconfigured_container.json"), now_ms=NOW_MS)
    for finding in findings:
        data = finding.to_dict()
        assert data["title"] and not data["title"].startswith(finding.code)
        assert data["impact"], finding.code
        assert data["fix_steps"], finding.code
        assert data["category"] != "configuration", finding.code
        assert data["evidence"]


def test_explanation_catalog_and_categories_cover_the_same_codes():
    assert set(EXPLANATIONS) == set(CATEGORY_BY_CODE)


# ---------------------------------------------------------------------------
# One mistake at a time
# ---------------------------------------------------------------------------


def _m_event_name_missing(d):
    _tag(d, "12")["parameter"] = [p for p in _tag(d, "12")["parameter"] if p["key"] != "eventName"]


def _m_event_name_hyphen(d):
    _set_param(_tag(d, "12"), "eventName", "outbound-click")


def _m_event_name_too_long(d):
    _set_param(_tag(d, "12"), "eventName", "a" * 41)


def _m_event_name_reserved_prefix(d):
    _set_param(_tag(d, "12"), "eventName", "google_outbound")


def _m_event_name_reserved_auto(d):
    _set_param(_tag(d, "12"), "eventName", "first_visit")


def _m_event_name_case(d):
    _set_param(_tag(d, "12"), "eventName", "Outbound_Click")


def _m_param_reserved(d):
    _event_rows(_tag(d, "12")).append(_row("ga_session", "x"))


def _m_param_spaces(d):
    _event_rows(_tag(d, "12")).append(_row("link text", "{{Click URL}}"))


def _m_too_many_params(d):
    _event_rows(_tag(d, "12")).extend(_row(f"p_{i}", "x") for i in range(25))


def _m_literal_email(d):
    _event_rows(_tag(d, "12")).append(_row("contact", "jane.doe@example.com"))


def _m_variable_typo(d):
    _event_rows(_tag(d, "11"))[1]["map"][1]["value"] = "{{DLV - ecommerce.valeu}}"


def _m_builtin_disabled(d):
    d["containerVersion"]["builtInVariable"] = [
        b for b in d["containerVersion"]["builtInVariable"] if b["name"] != "Click URL"
    ]


def _m_trigger_deleted(d):
    d["containerVersion"]["trigger"] = [
        t for t in d["containerVersion"]["trigger"] if t["triggerId"] != "20"
    ]


def _m_blocked_by_own_trigger(d):
    _tag(d, "12")["blockingTriggerId"] = ["22"]


def _m_regex_lookbehind(d):
    _trigger(d, "22")["filter"][0]["parameter"][1]["value"] = "(?<!www)\\.example\\.com"


def _m_regex_broken(d):
    _trigger(d, "22")["filter"][0]["parameter"][1]["value"] = "^https?://(www"


def _m_custom_event_no_filter(d):
    _trigger(d, "20").pop("customEventFilter")


def _m_custom_event_case_trailing(d):
    _trigger(d, "20")["customEventFilter"][0]["parameter"][1]["value"] = " purchase"


def _m_variable_self_reference(d):
    _var(d, "32").update(
        {
            "type": "c",
            "parameter": [{"type": "TEMPLATE", "key": "value", "value": "{{dlv_currency}}"}],
        }
    )


def _m_dlv_bracket_path(d):
    _set_param(_var(d, "33"), "name", "ecommerce['items']")


def _m_dlv_version_1(d):
    _set_param(_var(d, "33"), "dataLayerVersion", "1")


def _m_cjs_not_function(d):
    d["containerVersion"]["variable"].append(
        {
            "variableId": "40",
            "name": "CJS - path",
            "type": "jsm",
            "parameter": [
                {"type": "TEMPLATE", "key": "javascript", "value": "return location.pathname;"}
            ],
        }
    )
    _event_rows(_tag(d, "12")).append(_row("page_path", "{{CJS - path}}"))


def _m_lookup_no_default(d):
    d["containerVersion"]["variable"].append(
        {
            "variableId": "41",
            "name": "LT - stream",
            "type": "smm",
            "parameter": [{"type": "TEMPLATE", "key": "input", "value": "{{Page Hostname}}"}],
        }
    )
    _event_rows(_tag(d, "12")).append(_row("stream", "{{LT - stream}}"))


def _m_unused_variable(d):
    d["containerVersion"]["variable"].append(
        {
            "variableId": "42",
            "name": "Const - leftover",
            "type": "c",
            "parameter": [{"type": "TEMPLATE", "key": "value", "value": "x"}],
        }
    )


def _m_manual_page_view(d):
    _set_param(_tag(d, "12"), "eventName", "page_view")


def _m_lowercase_measurement_id(d):
    _set_param(_tag(d, "12"), "measurementIdOverride", "G-clean1234")


def _m_ua_id(d):
    _set_param(_tag(d, "10"), "tagId", "UA-1234567-1")


def _m_second_config_same_id(d):
    second = copy.deepcopy(_tag(d, "10"))
    second.update(tagId="13", name="GA4 - Config (dupe)")
    d["containerVersion"]["tag"].append(second)


def _m_missing_measurement(d):
    _tag(d, "12")["parameter"] = [
        p for p in _tag(d, "12")["parameter"] if p["key"] != "measurementIdOverride"
    ]


def _m_purchase_missing_transaction(d):
    rows = _event_rows(_tag(d, "11"))
    rows[:] = [r for r in rows if r["map"][0]["value"] != "transaction_id"]


def _m_two_purchase_tags(d):
    dupe = copy.deepcopy(_tag(d, "11"))
    dupe.update(tagId="14", name="GA4 - purchase (copy)")
    d["containerVersion"]["tag"].append(dupe)


def _m_html_no_script(d):
    d["containerVersion"]["tag"].append(
        _html_tag("15", "CHTML - clarity", "window.clarity = window.clarity || function(){};")
    )


def _m_html_gtag(d):
    d["containerVersion"]["tag"].append(
        _html_tag("15", "CHTML - gtag", "<script>gtag('config', 'G-CLEAN1234');</script>")
    )


def _m_html_nested_gtm(d):
    d["containerVersion"]["tag"].append(
        _html_tag(
            "15",
            "CHTML - agency container",
            "<script src='https://www.googletagmanager.com/gtm.js?id=GTM-XYZ'></script>",
        )
    )


def _m_html_document_write(d):
    d["containerVersion"]["tag"].append(
        _html_tag("15", "CHTML - legacy widget", "<script>document.write('<div></div>');</script>")
    )


def _m_pixel_no_consent_anywhere(d):
    d["containerVersion"]["tag"].append(
        _html_tag("15", "CHTML - TikTok", "<script>ttq.load('ABC'); ttq.page();</script>")
    )


def _m_pixel_without_consent_when_cmp_present(d):
    tags = d["containerVersion"]["tag"]
    tags.append(
        _html_tag(
            "15",
            "CMP - defaults",
            "<script>gtag('consent','default',{ad_storage:'denied'});</script>",
            "2147479572",
        )
    )
    tags.append(_html_tag("16", "CHTML - LinkedIn", "<script>_linkedin_partner_id='1';</script>"))


def _m_tracking_on_consent_init(d):
    _tag(d, "12")["firingTriggerId"] = ["2147479572"]


def _m_schedule_expired(d):
    _tag(d, "12")["scheduleEndMs"] = str(NOW_MS - 86_400_000)


def _m_setup_tag_missing(d):
    _tag(d, "12")["setupTag"] = [{"tagName": "Deleted helper"}]


def _m_setup_tag_paused(d):
    d["containerVersion"]["tag"].append(
        _html_tag("15", "Helper", "<script>window.h=1;</script>", paused=True)
    )
    _tag(d, "12")["setupTag"] = [{"tagName": "Helper"}]


def _m_ads_missing_label(d):
    d["containerVersion"]["tag"].append(
        {
            "tagId": "15",
            "name": "Ads - purchase",
            "type": "awct",
            "parameter": [{"type": "TEMPLATE", "key": "conversionId", "value": "123456"}],
            "firingTriggerId": ["20"],
        }
    )


def _m_pii_via_variable(d):
    d["containerVersion"]["variable"].append(
        {
            "variableId": "43",
            "name": "DLV - customer",
            "type": "v",
            "parameter": [{"type": "TEMPLATE", "key": "name", "value": "user.phone_number"}],
        }
    )
    _event_rows(_tag(d, "11")).append(_row("customer", "{{DLV - customer}}"))


def _trigger_group(trigger_id: str, members: list[str]) -> dict:
    return {
        "triggerId": trigger_id,
        "name": f"Group {trigger_id}",
        "type": "TRIGGER_GROUP",
        "parameter": [
            {
                "type": "LIST",
                "key": "triggerIds",
                "list": [{"type": "TRIGGER_REFERENCE", "value": m} for m in members],
            }
        ],
    }


def _lookup_id_variable(d, rows: dict[str, str], default: str | None = None) -> None:
    params = [
        {"type": "TEMPLATE", "key": "input", "value": "{{Page Hostname}}"},
        {
            "type": "LIST",
            "key": "map",
            "list": [
                {
                    "type": "MAP",
                    "map": [
                        {"type": "TEMPLATE", "key": "key", "value": k},
                        {"type": "TEMPLATE", "key": "value", "value": v},
                    ],
                }
                for k, v in rows.items()
            ],
        },
    ]
    if default is not None:
        params += [
            {"type": "BOOLEAN", "key": "setDefaultValue", "value": "true"},
            {"type": "TEMPLATE", "key": "defaultValue", "value": default},
        ]
    d["containerVersion"]["variable"].append(
        {"variableId": "50", "name": "LT - GA4 ID", "type": "smm", "parameter": params}
    )
    _set_param(_tag(d, "10"), "tagId", "{{LT - GA4 ID}}")


def _m_trigger_group_deleted_member(d):
    d["containerVersion"]["trigger"].append(_trigger_group("60", ["20", "777"]))
    _tag(d, "12")["firingTriggerId"] = ["60"]


def _m_trigger_group_empty(d):
    d["containerVersion"]["trigger"].append(_trigger_group("60", []))
    _tag(d, "12")["firingTriggerId"] = ["60"]


def _m_timer_unlimited(d):
    d["containerVersion"]["trigger"].append(
        {
            "triggerId": "61",
            "name": "Timer 5s",
            "type": "TIMER",
            "interval": {"type": "TEMPLATE", "value": "5000"},
            "limit": {"type": "TEMPLATE", "value": ""},
        }
    )
    _tag(d, "12")["firingTriggerId"] = ["61"]


def _m_google_tag_on_history_change(d):
    d["containerVersion"]["trigger"].append(
        {"triggerId": "62", "name": "History Change", "type": "HISTORY_CHANGE"}
    )
    _tag(d, "10")["firingTriggerId"].append("62")


def _m_custom_template_missing(d):
    d["containerVersion"]["tag"].append(
        {
            "tagId": "15",
            "name": "Vendor - pixel",
            "type": "cvt_KDDGR_77",
            "parameter": [],
            "firingTriggerId": ["2147479553"],
        }
    )


def _m_lookup_table_bad_id_row(d):
    _lookup_id_variable(d, {"www.example.com": "G-CLEAN1234", "staging.example.com": "UA-999-1"})


def _m_lookup_table_bad_default(d):
    _lookup_id_variable(d, {"www.example.com": "G-CLEAN1234"}, default="G-clean1234 ")


MUTATIONS = [
    (_m_event_name_missing, "ga4_event_missing_name"),
    (_m_event_name_hyphen, "ga4_event_name_invalid"),
    (_m_event_name_too_long, "ga4_event_name_invalid"),
    (_m_event_name_reserved_prefix, "ga4_event_name_reserved"),
    (_m_event_name_reserved_auto, "ga4_event_name_reserved"),
    (_m_event_name_case, "ga4_event_name_case"),
    (_m_param_reserved, "ga4_parameter_name_reserved"),
    (_m_param_spaces, "ga4_parameter_name_invalid"),
    (_m_too_many_params, "ga4_too_many_parameters"),
    (_m_literal_email, "pii_in_ga4_parameter"),
    (_m_pii_via_variable, "pii_in_ga4_parameter"),
    (_m_variable_typo, "unresolved_variable"),
    (_m_builtin_disabled, "builtin_variable_not_enabled"),
    (_m_trigger_deleted, "dangling_trigger_reference"),
    (_m_blocked_by_own_trigger, "tag_blocked_by_own_trigger"),
    (_m_regex_lookbehind, "trigger_regex_unsupported_syntax"),
    (_m_regex_broken, "invalid_trigger_regex"),
    (_m_custom_event_no_filter, "custom_event_trigger_empty"),
    (_m_custom_event_case_trailing, "custom_event_name_whitespace"),
    (_m_variable_self_reference, "variable_self_reference"),
    (_m_dlv_bracket_path, "datalayer_variable_bad_path"),
    (_m_dlv_version_1, "datalayer_variable_version_1"),
    (_m_cjs_not_function, "custom_js_variable_invalid"),
    (_m_lookup_no_default, "lookup_table_no_default"),
    (_m_unused_variable, "unused_variable"),
    (_m_manual_page_view, "ga4_duplicate_page_view"),
    (_m_lowercase_measurement_id, "invalid_measurement_id"),
    (_m_ua_id, "invalid_measurement_id"),
    (_m_second_config_same_id, "duplicate_measurement_id"),
    (_m_missing_measurement, "ga4_event_missing_measurement_id"),
    (_m_purchase_missing_transaction, "ga4_ecommerce_missing_params"),
    (_m_two_purchase_tags, "duplicate_ga4_event_delivery"),
    (_m_html_no_script, "custom_html_missing_script_tag"),
    (_m_html_gtag, "custom_html_hardcoded_analytics"),
    (_m_html_nested_gtm, "custom_html_nested_container"),
    (_m_html_document_write, "custom_html_document_write"),
    (_m_pixel_no_consent_anywhere, "no_consent_configuration"),
    (_m_pixel_without_consent_when_cmp_present, "marketing_tag_without_consent_check"),
    (_m_tracking_on_consent_init, "tag_on_consent_init_trigger"),
    (_m_schedule_expired, "tag_schedule_expired"),
    (_m_setup_tag_missing, "sequenced_tag_missing"),
    (_m_setup_tag_paused, "sequenced_tag_paused"),
    (_m_ads_missing_label, "ads_conversion_missing_ids"),
    (_m_trigger_group_deleted_member, "trigger_group_missing_member"),
    (_m_trigger_group_empty, "trigger_group_missing_member"),
    (_m_timer_unlimited, "timer_trigger_unlimited"),
    (_m_google_tag_on_history_change, "google_tag_on_history_change"),
    (_m_custom_template_missing, "custom_template_missing"),
    (_m_lookup_table_bad_id_row, "invalid_measurement_id"),
    (_m_lookup_table_bad_default, "invalid_measurement_id"),
]


@pytest.mark.parametrize(
    ("mutate", "expected"), MUTATIONS, ids=[m.__name__.removeprefix("_m_") for m, _ in MUTATIONS]
)
def test_single_mistake_is_detected(mutate, expected):
    doc = _load("clean_container.json")
    mutate(doc)
    assert expected in _codes(doc)


def test_every_explained_code_is_exercised_by_a_test():
    exercised = {code for _, code in MUTATIONS}
    exercised |= set(_codes(_load("misconfigured_container.json")))
    exercised |= {
        "duplicate_tag_name",
        "duplicate_trigger_name",
        "tag_without_trigger",
        "trigger_without_tag",
    }
    assert set(EXPLANATIONS) - exercised == set()


def test_typo_gets_a_closest_match_hint():
    doc = _load("clean_container.json")
    _m_variable_typo(doc)
    finding = next(
        f for f in analyze_container(doc, now_ms=NOW_MS) if f.code == "unresolved_variable"
    )
    assert "Did you mean {{DLV - ecommerce.value}}?" in finding.message


def test_lookup_table_finding_names_the_offending_row():
    doc = _load("clean_container.json")
    _m_lookup_table_bad_id_row(doc)
    finding = next(
        f for f in analyze_container(doc, now_ms=NOW_MS) if f.code == "invalid_measurement_id"
    )
    assert "'staging.example.com'" in finding.message
    assert "Universal Analytics" in finding.message


def test_bad_datalayer_path_suggests_dot_notation():
    finding = next(
        f
        for f in analyze_container(_load("misconfigured_container.json"), now_ms=NOW_MS)
        if f.code == "datalayer_variable_bad_path"
    )
    assert "'ecommerce.items.0.price'" in finding.message


# ---------------------------------------------------------------------------
# Things that look like mistakes but are not
# ---------------------------------------------------------------------------


def _negative_send_page_view_disabled(d):
    _set_param(_tag(d, "12"), "eventName", "page_view")
    _tag(d, "10")["parameter"].append(
        {"type": "LIST", "key": "configSettingsTable", "list": [_row("send_page_view", "false")]}
    )


def _negative_ecommerce_from_datalayer(d):
    tag = _tag(d, "11")
    tag["parameter"] = [p for p in tag["parameter"] if p["key"] != "eventSettingsTable"]
    tag["parameter"].append({"type": "BOOLEAN", "key": "sendEcommerceData", "value": "true"})
    # The table was the only user of these dataLayer variables.
    d["containerVersion"]["variable"] = []


def _negative_document_write_supported(d):
    d["containerVersion"]["tag"].append(
        _html_tag(
            "15",
            "CHTML - legacy widget",
            "<script>document.write('<i></i>');</script>",
            parameter=[
                {
                    "type": "TEMPLATE",
                    "key": "html",
                    "value": "<script>document.write('<i></i>');</script>",
                },
                {"type": "BOOLEAN", "key": "supportDocumentWrite", "value": "true"},
            ],
        )
    )


def _negative_pixel_requires_consent(d):
    tags = d["containerVersion"]["tag"]
    tags.append(
        _html_tag(
            "15", "CMP - defaults", "<script>gtag('consent','default',{});</script>", "2147479572"
        )
    )
    tags.append(
        _html_tag(
            "16",
            "CHTML - Meta",
            "<script>fbq('track','PageView');</script>",
            consentSettings={"consentStatus": "NEEDED"},
        )
    )


def _negative_ads_ids_from_constant(d):
    d["containerVersion"]["variable"].append(
        {
            "variableId": "44",
            "name": "Const - Ads label",
            "type": "c",
            "parameter": [{"type": "TEMPLATE", "key": "value", "value": "AbC"}],
        }
    )
    d["containerVersion"]["tag"].append(
        {
            "tagId": "15",
            "name": "Ads - purchase",
            "type": "awct",
            "parameter": [
                {"type": "TEMPLATE", "key": "conversionId", "value": "123456"},
                {"type": "TEMPLATE", "key": "conversionLabel", "value": "{{Const - Ads label}}"},
            ],
            "firingTriggerId": ["20"],
        }
    )


def _negative_future_schedule(d):
    _tag(d, "12")["scheduleEndMs"] = str(NOW_MS + 86_400_000)


def _negative_dynamic_event_name(d):
    d["containerVersion"]["variable"].append(
        {
            "variableId": "45",
            "name": "DLV - event",
            "type": "v",
            "parameter": [{"type": "TEMPLATE", "key": "name", "value": "event"}],
        }
    )
    _set_param(_tag(d, "12"), "eventName", "{{DLV - event}}")


def _negative_trigger_group_members_count_as_used(d):
    d["containerVersion"]["trigger"].append(
        {
            "triggerId": "63",
            "name": "Scroll 50",
            "type": "SCROLL_DEPTH",
        }
    )
    d["containerVersion"]["trigger"].append(_trigger_group("60", ["22", "63"]))
    _tag(d, "12")["firingTriggerId"] = ["60"]


def _negative_timer_with_limit(d):
    d["containerVersion"]["trigger"].append(
        {
            "triggerId": "61",
            "name": "Engaged 30s",
            "type": "TIMER",
            "interval": {"type": "TEMPLATE", "value": "30000"},
            "limit": {"type": "TEMPLATE", "value": "1"},
        }
    )
    _tag(d, "12")["firingTriggerId"].append("61")


def _negative_custom_template_present(d):
    d["containerVersion"]["customTemplate"] = [{"templateId": "77", "name": "Vendor pixel"}]
    _m_custom_template_missing(d)


def _negative_lookup_table_valid_ids(d):
    _lookup_id_variable(
        d, {"www.example.com": "G-CLEAN1234", "staging.example.com": "G-STAGE999"}, "G-CLEAN1234"
    )


NEGATIVES = [
    _negative_send_page_view_disabled,
    _negative_ecommerce_from_datalayer,
    _negative_document_write_supported,
    _negative_pixel_requires_consent,
    _negative_ads_ids_from_constant,
    _negative_future_schedule,
    _negative_dynamic_event_name,
    _negative_trigger_group_members_count_as_used,
    _negative_timer_with_limit,
    _negative_custom_template_present,
    _negative_lookup_table_valid_ids,
]


@pytest.mark.parametrize(
    "mutate", NEGATIVES, ids=[m.__name__.removeprefix("_negative_") for m in NEGATIVES]
)
def test_correct_patterns_are_not_flagged(mutate):
    doc = _load("clean_container.json")
    mutate(doc)
    assert [f.to_dict() for f in analyze_container(doc, now_ms=NOW_MS)] == []


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_text_output_explains_each_finding():
    result = CliRunner().invoke(
        cli.main, ["gtm", "inspect", str(FIXTURES / "misconfigured_container.json")]
    )
    assert result.exit_code == 0, result.output
    assert result.output.startswith("GTM audit: ")
    assert "== HIGH (" in result.output
    for label in ("Where:", "What's wrong:", "Why it matters:", "How to fix", "Evidence:"):
        assert label in result.output


def test_cli_fail_on_and_min_severity():
    path = str(FIXTURES / "misconfigured_container.json")
    runner = CliRunner()
    failed = runner.invoke(cli.main, ["gtm", "inspect", path, "--fail-on", "high", "--brief"])
    assert failed.exit_code == 1
    clean = runner.invoke(
        cli.main, ["gtm", "inspect", str(FIXTURES / "clean_container.json"), "--fail-on", "low"]
    )
    assert clean.exit_code == 0
    assert "No GTM configuration problems found." in clean.output
    filtered = runner.invoke(
        cli.main, ["gtm", "inspect", path, "--format", "json", "--min-severity", "medium"]
    )
    payload = json.loads(filtered.output)
    assert {f["severity"] for f in payload["findings"]} <= {"critical", "high", "medium"}
    assert payload["summary"]["low"] == 0
    first = payload["findings"][0]
    assert {"title", "impact", "fix_steps", "category", "object_name"} <= set(first)
