import json
from datetime import datetime, timezone

import pytest
from click.testing import CliRunner
from pytagmanager.cli import main
from pytagmanager.cmp import ConsentTagAuditor, RequestObservation, load_tag_map

NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


def req(url, category="analytics", phase="initial"):
    host = url.split("/")[2]
    return RequestObservation(url=url, method="GET", category=category, phase=phase, host=host)


def record(status="active", purposes=None, vendors=None, **extra):
    rec = {
        "schema": "consent.v1",
        "consent_id": "cns_1",
        "subject_id": "persona-7",
        "source": "cmp",
        "policy_version": "2026.1",
        "consent_revision": 3,
        "jurisdiction": "IN",
        "status": status,
        "purposes": purposes or {"analytics": "granted", "advertising": "denied"},
        "vendors": {"google": "granted", "meta": "granted"} if vendors is None else vendors,
        "collected_at": "2026-12-01T00:00:00Z",
        "effective_at": "2026-12-01T00:00:00Z",
    }
    rec.update(extra)
    return rec


GA = req("https://region1.google-analytics.com/g/collect")
META = req("https://www.facebook.com/tr", category="advertising")
UNKNOWN = req("https://pixel.example-ads.net/p", category="advertising")


def rules(findings):
    return sorted((f.rule_id, f.component) for f in findings)


def test_granted_purpose_and_vendor_produce_no_finding():
    assert ConsentTagAuditor(record(), now=NOW).audit([GA]) == ()


def test_denied_purpose_is_reported_against_consent():
    findings = ConsentTagAuditor(record(), now=NOW).audit([GA, META])
    assert rules(findings) == [("consent.tag_fired_against_consent", "tag:meta")]
    assert findings[0].severity == "high"
    assert "purpose denied" in findings[0].message


def test_vendor_denial_and_withdrawal():
    rec = record(purposes={"analytics": "granted"}, vendors={"google": "denied"})
    findings = ConsentTagAuditor(rec, now=NOW).audit([GA])
    assert "vendor denied" in findings[0].message

    withdrawn = record(status="withdrawn", withdrawn_at="2026-12-02T00:00:00Z")
    findings = ConsentTagAuditor(withdrawn, now=NOW).audit([GA])
    assert findings[0].rule_id == "consent.tag_fired_against_consent"
    assert "withdrawn" in findings[0].message


def test_not_collected_and_expired_are_unknown_not_permission():
    rec = record(purposes={"analytics": "granted"}, vendors={})
    findings = ConsentTagAuditor(rec, now=NOW).audit([GA])
    assert findings[0].rule_id == "consent.tag_fired_without_known_consent"
    assert "vendor not collected" in findings[0].message

    expired = record(expires_at="2026-12-05T00:00:00Z")
    findings = ConsentTagAuditor(expired, now=NOW).audit([GA])
    assert findings[0].rule_id == "consent.tag_fired_without_known_consent"
    assert "expired" in findings[0].message


def test_without_record_only_attribution_is_reported():
    findings = ConsentTagAuditor().audit([GA, UNKNOWN])
    assert rules(findings) == [
        ("consent.tag_fired_without_record", "tag:google"),
        ("consent.tag_unmapped", "host:pixel.example-ads.net"),
    ]


def test_tag_map_attributes_and_detects_purpose_mismatch():
    tags = load_tag_map(
        {
            "tags": [
                {
                    "tag": "ga4",
                    "vendor": "google",
                    "purposes": ["analytics"],
                    "hosts": ["google-analytics.com", "doubleclick.net"],
                },
                {
                    "tag": "house_pixel",
                    "vendor": "acme",
                    "purposes": ["advertising"],
                    "hosts": ["example-ads.net"],
                },
            ]
        }
    )
    rec = record(
        purposes={"analytics": "granted", "advertising": "granted"},
        vendors={"google": "granted", "acme": "denied"},
    )
    ads = req("https://stats.g.doubleclick.net/g/collect", category="advertising")
    findings = ConsentTagAuditor(rec, tags=tags, now=NOW).audit([GA, ads, UNKNOWN])
    assert rules(findings) == [
        ("consent.tag_fired_against_consent", "tag:house_pixel"),
        ("consent.tag_purpose_mismatch", "tag:ga4"),
    ]


def test_essential_purposes_are_not_checked_against_the_record():
    tags = load_tag_map(
        {
            "tags": [
                {
                    "tag": "cdn",
                    "vendor": "acme",
                    "purposes": ["essential"],
                    "hosts": ["cdn.acme.test"],
                }
            ]
        }
    )
    findings = ConsentTagAuditor(record(), tags=tags, now=NOW).audit(
        [req("https://cdn.acme.test/app.js", category="other")]
    )
    assert findings == ()


def test_findings_never_contain_the_subject_id_or_query_strings():
    findings = ConsentTagAuditor(record(), now=NOW).audit([META])
    text = json.dumps([f.to_dict() for f in findings])
    assert "persona-7" not in text


@pytest.mark.parametrize(
    "bad",
    [
        {"schema": "consent.v2"},
        {**record(), "status": "maybe"},
        {**record(), "purposes": {"analytics": "yes"}},
        {**record(), "consent_revision": 0},
    ],
)
def test_invalid_records_are_rejected(bad):
    with pytest.raises(ValueError):
        ConsentTagAuditor(bad)


def test_tag_map_validation():
    with pytest.raises(ValueError, match="unknown purposes"):
        load_tag_map({"tags": [{"tag": "x", "vendor": "v", "purposes": ["fun"], "hosts": ["h"]}]})
    with pytest.raises(ValueError, match="unknown fields"):
        load_tag_map(
            {
                "tags": [
                    {"tag": "x", "vendor": "v", "purposes": ["analytics"], "hosts": ["h"], "z": 1}
                ]
            }
        )


def test_cli_tags_command(tmp_path):
    report = {"url": "https://shop.test/", "requests": [r.to_dict() for r in (GA, META)]}
    (tmp_path / "report.json").write_text(json.dumps(report))
    (tmp_path / "record.json").write_text(json.dumps(record()))
    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "cmp",
            "tags",
            str(tmp_path / "report.json"),
            "--consent-record",
            str(tmp_path / "record.json"),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert [f["rule_id"] for f in payload["findings"]] == ["consent.tag_fired_against_consent"]

    clean = record(purposes={"analytics": "granted", "advertising": "granted"})
    (tmp_path / "record.json").write_text(json.dumps(clean))
    result = runner.invoke(
        main,
        [
            "cmp",
            "tags",
            str(tmp_path / "report.json"),
            "--consent-record",
            str(tmp_path / "record.json"),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "No consent findings" in result.output
