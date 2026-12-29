"""Human-readable and JSON rendering for a `StaticScanResult`, mirroring
`dictionary/report.py`'s terminal/JSON split.
"""

from __future__ import annotations

from collections.abc import Sequence

from pytagmanager.tagexec.duplicates import DuplicateFinding
from pytagmanager.tagexec.server_side import ServerSideIndicator
from pytagmanager.tagexec.static_scan import StaticScanResult

JSON_SCHEMA_VERSION = 1


def render_static_scan_report(
    result: StaticScanResult, delayed_container_ids: tuple[str, ...] = ()
) -> str:
    lines = [f"PyTagManager Tag Execution Static Scan: {result.page_url}", "=" * 40, ""]

    if result.gtm_containers:
        lines.append(f"GTM containers ({len(result.gtm_containers)}):")
        for container in result.gtm_containers:
            delayed_marker = (
                " [delayed-load]" if container.container_id in delayed_container_ids else ""
            )
            lines.append(
                f"  - {container.container_id} via {container.load_mechanism}{delayed_marker}"
            )
        if result.has_multiple_gtm_containers:
            lines.append("  WARNING: multiple distinct GTM containers detected on this page.")
        lines.append("")
    else:
        lines.append("No GTM containers detected.")
        lines.append("")

    if result.vendors:
        lines.append(f"Vendor implementations ({len(result.vendors)}):")
        by_category: dict = {}
        for vendor in result.vendors:
            by_category.setdefault(vendor.category, []).append(vendor)
        for category in sorted(by_category):
            lines.append(f"  {category}:")
            for vendor in by_category[category]:
                account = f" {vendor.account_id}" if vendor.account_id else ""
                lines.append(
                    f"    - {vendor.vendor}{account} ({vendor.evidence}) "
                    f"[{vendor.confidence} confidence]"
                )
        lines.append("")
    else:
        lines.append("No known vendor implementations detected.")
        lines.append("")

    if result.network:
        lines.append(f"Seen in network traffic ({len(result.network)}):")
        for match in result.network:
            accounts = f" {', '.join(match.account_ids)}" if match.account_ids else ""
            what = "sent data" if match.role == "beacon" else "loaded code"
            if match.failed:
                what = "request failed or was blocked"
            lines.append(
                f"  - {match.provider.name}{accounts}: {what} ({match.evidence}) "
                f"[{match.confidence} confidence]"
            )
        lines.append("")

    return "\n".join(lines)


def build_static_scan_json(
    result: StaticScanResult, delayed_container_ids: tuple[str, ...] = ()
) -> dict:
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "page_url": result.page_url,
        "gtm_containers": [
            {
                "container_id": c.container_id,
                "load_mechanism": c.load_mechanism,
                "delayed_load": c.container_id in delayed_container_ids,
            }
            for c in result.gtm_containers
        ],
        "multiple_gtm_containers": result.has_multiple_gtm_containers,
        "vendors": [
            {
                "vendor": v.vendor,
                "category": v.category,
                "evidence": v.evidence,
                "account_id": v.account_id,
                "confidence": v.confidence,
                "rule_version": v.rule_version,
            }
            for v in result.vendors
        ],
        "network": [m.to_dict() for m in result.network],
    }


def render_duplicate_findings(findings: Sequence[DuplicateFinding]) -> list[str]:
    """Rendered as a list of lines (not a full report string) so callers
    like `pytagmanager diagnose` can splice this section into their own
    larger report alongside diagnostics/traces, mirroring how
    `render_terminal_report`'s "ADDITIONAL FINDINGS" section is built."""
    if not findings:
        return []
    lines = ["DUPLICATE/CONFLICTING TAG IMPLEMENTATIONS", "-" * 41]
    for finding in findings:
        lines.append(f"  - [{finding.confidence}] {finding.message}")
    lines.append("")
    return lines


def build_duplicate_findings_json(findings: Sequence[DuplicateFinding]) -> list[dict]:
    return [
        {
            "kind": finding.candidate.kind,
            "description": finding.candidate.description,
            "involved": list(finding.candidate.involved),
            "confidence": finding.confidence,
            "message": finding.message,
            "runtime_evidence": [
                {
                    "journey_id": e.journey_id,
                    "business_event": e.business_event,
                    "request_count": e.request_count,
                    "request_urls": list(e.request_urls),
                    "payload_similarity": round(e.payload_similarity, 4),
                }
                for e in finding.runtime_evidence
            ],
        }
        for finding in findings
    ]


def render_server_side_indicators(
    indicators: Sequence[ServerSideIndicator],
) -> list[str]:
    if not indicators:
        return []
    lines = [
        "SERVER-SIDE TAGGING INDICATORS (hedged -- not confirmed from the browser)",
        "-" * 71,
    ]
    for indicator in indicators:
        lines.append(f"  - [{indicator.confidence}] {indicator.message}")
    lines.append("")
    return lines


def build_server_side_indicators_json(
    indicators: Sequence[ServerSideIndicator],
) -> list[dict]:
    return [
        {
            "kind": i.kind,
            "page_url": i.page_url,
            "business_event": i.business_event,
            "evidence": i.evidence,
            "confidence": i.confidence,
            "message": i.message,
        }
        for i in indicators
    ]
