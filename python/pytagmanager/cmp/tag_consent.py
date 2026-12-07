"""Audit observed tag requests against a ``consent.v1`` record.

PyTagManager observes; it does not enforce. ``ConsentTagAuditor`` maps each
observed request to the tag, vendor and purposes it serves, then compares
that with the consent the CMP recorded for the session being audited (a
``consent.v1`` record, the stack's shared contract from pyconsent). It
reports:

``consent.tag_fired_against_consent``      the record denies the purpose or
                                           the vendor, or is withdrawn
``consent.tag_fired_without_known_consent`` the record does not cover the
                                           purpose or vendor, or needs
                                           revalidation (expired, invalidated)
``consent.tag_fired_without_record``       consent-based tags fired and no
                                           record was supplied for the session
``consent.tag_purpose_mismatch``           a tag declared for one purpose sent
                                           data to an endpoint known to serve
                                           another
``consent.tag_unmapped``                   a tracking request no vendor rule or
                                           tag declaration covers, so it cannot
                                           be checked

Purposes whose legal basis is not consent (``essential``, ``transactional``)
are not checked against the record. Findings are evidence for review, not a
legal determination. Evidence keeps origin and path only; the record's
subject id never appears in a finding.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pytagmanager.cmp.models import CmpEvidence, CmpFinding, RequestObservation

CONSENT_PURPOSES = frozenset(
    {
        "analytics",
        "personalization",
        "advertising",
        "sale_sharing",
        "marketing_email",
        "marketing_calls",
    }
)
NON_CONSENT_PURPOSES = frozenset({"essential", "transactional"})
KNOWN_PURPOSES = CONSENT_PURPOSES | NON_CONSENT_PURPOSES

_REPORTED_REQUEST_LIMIT = 5


@dataclass(frozen=True)
class VendorRule:
    """A request to one of ``hosts`` (optionally under ``path_markers``) is
    sent to ``vendor`` for ``purpose``."""

    vendor: str
    purpose: str
    hosts: tuple[str, ...]
    path_markers: tuple[str, ...] = ()

    def matches(self, host: str, path: str) -> bool:
        host = host.lower()
        if not any(host == h or host.endswith("." + h) for h in self.hosts):
            return False
        return not self.path_markers or any(m in path for m in self.path_markers)


# Ordered: the first matching rule wins, so specific rules come first.
DEFAULT_VENDOR_RULES: tuple[VendorRule, ...] = (
    VendorRule("google", "analytics", ("google-analytics.com", "analytics.google.com")),
    VendorRule(
        "google",
        "advertising",
        ("doubleclick.net", "googleadservices.com", "googlesyndication.com"),
    ),
    VendorRule("google", "analytics", ("googletagmanager.com",), ("/g/collect",)),
    VendorRule("meta", "advertising", ("facebook.com", "facebook.net")),
    VendorRule("tiktok", "advertising", ("tiktok.com", "tiktokw.us")),
    VendorRule("linkedin", "advertising", ("linkedin.com", "licdn.com")),
    VendorRule("microsoft", "advertising", ("bat.bing.com",)),
    VendorRule("microsoft", "analytics", ("clarity.ms",)),
    VendorRule("pinterest", "advertising", ("pinterest.com", "pinimg.com")),
    VendorRule("snap", "advertising", ("snapchat.com", "sc-static.net")),
    VendorRule("criteo", "advertising", ("criteo.com", "criteo.net")),
    VendorRule("taboola", "advertising", ("taboola.com",)),
    VendorRule("outbrain", "advertising", ("outbrain.com",)),
    VendorRule("segment", "analytics", ("segment.io", "segment.com")),
    VendorRule("amplitude", "analytics", ("amplitude.com",)),
    VendorRule("mixpanel", "analytics", ("mixpanel.com",)),
    VendorRule("heap", "analytics", ("heap.io", "heapanalytics.com")),
    VendorRule("fullstory", "analytics", ("fullstory.com",)),
    VendorRule("hotjar", "analytics", ("hotjar.com", "hotjar.io")),
    VendorRule("posthog", "analytics", ("posthog.com",)),
    VendorRule("matomo", "analytics", ("matomo.cloud",)),
    VendorRule("plausible", "analytics", ("plausible.io",)),
)


@dataclass(frozen=True)
class TagRequirement:
    """What a tag declares it needs: its vendor and the purposes it serves.
    Requests to ``hosts`` are attributed to this tag."""

    tag: str
    vendor: str
    purposes: frozenset[str]
    hosts: tuple[str, ...]

    def matches(self, host: str) -> bool:
        host = host.lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)


def load_tag_map(data: Mapping[str, Any] | str | Path) -> tuple[TagRequirement, ...]:
    """Read tag declarations: ``{"tags": [{"tag", "vendor", "purposes",
    "hosts"}]}`` (a mapping, a JSON string or a path to a JSON file)."""
    if isinstance(data, Path):
        data = json.loads(data.read_text(encoding="utf-8"))
    elif isinstance(data, str):
        data = json.loads(data)
    if not isinstance(data, Mapping) or not isinstance(data.get("tags"), list):
        raise ValueError('tag map must be an object with a "tags" list')
    result = []
    for index, item in enumerate(data["tags"]):
        where = f"tags[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{where} must be an object")
        unknown = set(item) - {"tag", "vendor", "purposes", "hosts"}
        if unknown:
            raise ValueError(f"{where}: unknown fields {sorted(unknown)}")
        tag, vendor = item.get("tag"), item.get("vendor")
        purposes, hosts = item.get("purposes"), item.get("hosts")
        if not isinstance(tag, str) or not tag:
            raise ValueError(f"{where}.tag must be a non-empty string")
        if not isinstance(vendor, str) or not vendor:
            raise ValueError(f"{where}.vendor must be a non-empty string")
        if not isinstance(purposes, list) or not purposes:
            raise ValueError(f"{where}.purposes must be a non-empty list")
        bad = [p for p in purposes if p not in KNOWN_PURPOSES]
        if bad:
            raise ValueError(f"{where}.purposes: unknown purposes {bad}")
        if (
            not isinstance(hosts, list)
            or not hosts
            or not all(isinstance(h, str) and h for h in hosts)
        ):
            raise ValueError(f"{where}.hosts must be a non-empty list of host names")
        result.append(
            TagRequirement(
                tag=tag,
                vendor=vendor,
                purposes=frozenset(purposes),
                hosts=tuple(h.lower() for h in hosts),
            )
        )
    return tuple(result)


# -- the record -------------------------------------------------------------


@dataclass(frozen=True)
class _Record:
    consent_id: str
    revision: int
    status: str
    purposes: Mapping[str, str]
    vendors: Mapping[str, str]
    expires_at: datetime | None


def _state(value: Any, where: str) -> str:
    if value is True:
        return "granted"
    if value is False:
        return "denied"
    if value in ("granted", "denied", "not_collected"):
        return value
    raise ValueError(f"{where} must be granted, denied, not_collected or a boolean")


def _parse_record(record: Mapping[str, Any]) -> _Record:
    if not isinstance(record, Mapping):
        raise ValueError("consent record must be an object")
    if record.get("schema") != "consent.v1":
        raise ValueError("consent record must have schema consent.v1")
    status = record.get("status")
    if status not in ("active", "withdrawn", "expired", "invalidated"):
        raise ValueError("consent record status must be active, withdrawn, expired or invalidated")
    revision = record.get("consent_revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise ValueError("consent_revision must be an integer >= 1")
    purposes = record.get("purposes")
    if not isinstance(purposes, Mapping):
        raise ValueError("purposes must be an object")
    vendors = record.get("vendors") or {}
    if not isinstance(vendors, Mapping):
        raise ValueError("vendors must be an object")
    expires_at = None
    if record.get("expires_at"):
        try:
            expires_at = datetime.fromisoformat(str(record["expires_at"]).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("expires_at must be an RFC 3339 timestamp") from exc
        if expires_at.tzinfo is None:
            raise ValueError("expires_at needs a timezone")
    return _Record(
        consent_id=str(record.get("consent_id", "")),
        revision=revision,
        status=status,
        purposes={k: _state(v, f"purposes.{k}") for k, v in purposes.items()},
        vendors={k: _state(v, f"vendors.{k}") for k, v in vendors.items()},
        expires_at=expires_at,
    )


# -- the audit --------------------------------------------------------------


@dataclass(frozen=True)
class _Attribution:
    tag: str
    vendor: str
    purposes: frozenset[str]
    declared: bool
    inferred_purpose: str | None


class ConsentTagAuditor:
    """Compare observed requests with the consent recorded for the session.

    ``record`` is the ``consent.v1`` record the CMP holds for the audited
    session (for example a test persona), or ``None`` to audit only tag
    attribution. ``tags`` are optional declarations from :func:`load_tag_map`;
    without them requests are attributed by ``vendor_rules``.
    """

    def __init__(
        self,
        record: Mapping[str, Any] | None = None,
        *,
        tags: Sequence[TagRequirement] = (),
        vendor_rules: Sequence[VendorRule] = DEFAULT_VENDOR_RULES,
        now: datetime | None = None,
    ) -> None:
        self._record = _parse_record(record) if record is not None else None
        self._tags = tuple(tags)
        self._rules = tuple(vendor_rules)
        self._now = now

    def attribute(self, request: RequestObservation) -> _Attribution | None:
        host = request.host.lower()
        path = urlsplit(request.url).path.lower()
        rule = next((r for r in self._rules if r.matches(host, path)), None)
        inferred = rule.purpose if rule else None
        for tag in self._tags:
            if tag.matches(host):
                return _Attribution(tag.tag, tag.vendor, tag.purposes, True, inferred)
        if rule is None:
            return None
        return _Attribution(rule.vendor, rule.vendor, frozenset({rule.purpose}), False, inferred)

    def _decide(self, purpose: str, vendor: str) -> tuple[str, str]:
        """(``ok`` | ``violation`` | ``unknown``, reason)."""
        if purpose in NON_CONSENT_PURPOSES:
            return "ok", "legal_basis"
        record = self._record
        assert record is not None
        if record.status == "withdrawn":
            return "violation", "withdrawn"
        if record.status == "invalidated":
            return "unknown", "invalidated"
        now = self._now or datetime.now(timezone.utc)
        if record.status == "expired" or (
            record.expires_at is not None and record.expires_at <= now
        ):
            return "unknown", "expired"
        state = record.purposes.get(purpose, "not_collected")
        if state == "denied":
            return "violation", "purpose_denied"
        if state == "not_collected":
            return "unknown", "purpose_not_collected"
        vendor_state = record.vendors.get(vendor, "not_collected")
        if vendor_state == "denied":
            return "violation", "vendor_denied"
        if vendor_state == "not_collected":
            return "unknown", "vendor_not_collected"
        return "ok", "granted"

    def audit(
        self, requests: Iterable[RequestObservation], *, url: str = ""
    ) -> tuple[CmpFinding, ...]:
        groups: dict[tuple[str, str, str, str], list[RequestObservation]] = {}
        mismatches: dict[tuple[str, str], list[RequestObservation]] = {}
        unmapped: dict[str, list[RequestObservation]] = {}
        without_record: dict[tuple[str, str], list[RequestObservation]] = {}

        for request in requests:
            if request.category == "consent":
                continue
            attribution = self.attribute(request)
            if attribution is None:
                if request.is_tracking:
                    unmapped.setdefault(request.host, []).append(request)
                continue
            if (
                attribution.declared
                and attribution.inferred_purpose is not None
                and attribution.inferred_purpose not in attribution.purposes
            ):
                key = (attribution.tag, attribution.inferred_purpose)
                mismatches.setdefault(key, []).append(request)
            purposes = set(attribution.purposes)
            if attribution.inferred_purpose:
                purposes.add(attribution.inferred_purpose)
            for purpose in sorted(purposes):
                if self._record is None:
                    if purpose in CONSENT_PURPOSES:
                        without_record.setdefault((attribution.tag, purpose), []).append(request)
                    continue
                verdict, reason = self._decide(purpose, attribution.vendor)
                if verdict != "ok":
                    key = (verdict, reason, f"{attribution.tag}|{attribution.vendor}", purpose)
                    groups.setdefault(key, []).append(request)

        findings: list[CmpFinding] = []
        record_evidence = self._record_evidence()
        for (verdict, reason, tag_vendor, purpose), hits in sorted(groups.items()):
            tag, vendor = tag_vendor.split("|", 1)
            label = tag if tag == vendor else f"{tag} ({vendor})"
            if verdict == "violation":
                findings.append(
                    CmpFinding.create(
                        rule_id="consent.tag_fired_against_consent",
                        category="consent",
                        severity="high",
                        confidence="high-confidence",
                        title=f"{label} sent {purpose} data against recorded consent",
                        message=(
                            f"{len(hits)} request(s) to {label} serve {purpose}, but the consent "
                            f"record for this session says: {reason.replace('_', ' ')}."
                        ),
                        remediation=(
                            f"Gate {label} on {purpose} consent and on vendor consent for "
                            f"{vendor}; block it entirely once consent is withdrawn."
                        ),
                        component=f"tag:{tag}",
                        detection_method="observed requests compared with the session's consent.v1 record",
                        evidence=_request_evidence(hits, f"{label} request") + record_evidence,
                        subject=f"{url}:{tag}:{vendor}:{purpose}:{reason}",
                    )
                )
            else:
                findings.append(
                    CmpFinding.create(
                        rule_id="consent.tag_fired_without_known_consent",
                        category="consent",
                        severity="medium",
                        confidence="suspected",
                        title=f"{label} sent {purpose} data without known consent",
                        message=(
                            f"{len(hits)} request(s) to {label} serve {purpose}, and the consent "
                            f"record cannot confirm it ({reason.replace('_', ' ')}). Unknown "
                            "consent is not permission."
                        ),
                        remediation=(
                            "Make the CMP collect this purpose and vendor explicitly, or hold the "
                            "tag until consent is known."
                        ),
                        component=f"tag:{tag}",
                        detection_method="observed requests compared with the session's consent.v1 record",
                        evidence=_request_evidence(hits, f"{label} request") + record_evidence,
                        subject=f"{url}:{tag}:{vendor}:{purpose}:{reason}",
                    )
                )

        for (tag, purpose), hits in sorted(without_record.items()):
            findings.append(
                CmpFinding.create(
                    rule_id="consent.tag_fired_without_record",
                    category="consent",
                    severity="informational",
                    confidence="unverified",
                    title=f"{tag} sent {purpose} data; no consent record to compare",
                    message=(
                        f"{len(hits)} request(s) to {tag} serve {purpose}, a consent-based "
                        "purpose. Supply the session's consent.v1 record to check them."
                    ),
                    remediation="Re-run the audit with --consent-record for a known test persona.",
                    component=f"tag:{tag}",
                    detection_method="vendor attribution of observed requests",
                    evidence=_request_evidence(hits, f"{tag} request"),
                    subject=f"{url}:{tag}:{purpose}:no_record",
                )
            )

        for (tag, purpose), hits in sorted(mismatches.items()):
            findings.append(
                CmpFinding.create(
                    rule_id="consent.tag_purpose_mismatch",
                    category="consent",
                    severity="medium",
                    confidence="high-confidence",
                    title=f"{tag} reached a {purpose} endpoint it does not declare",
                    message=(
                        f"{tag} is declared for other purposes, but {len(hits)} of its request(s) "
                        f"went to an endpoint that serves {purpose}. Consent checks based on the "
                        "declaration would miss this."
                    ),
                    remediation=f"Add {purpose} to the tag's declared purposes, or stop the {purpose} calls.",
                    component=f"tag:{tag}",
                    detection_method="tag declaration compared with known vendor endpoints",
                    evidence=_request_evidence(hits, f"{tag} request"),
                    subject=f"{url}:{tag}:{purpose}:mismatch",
                )
            )

        for host, hits in sorted(unmapped.items()):
            findings.append(
                CmpFinding.create(
                    rule_id="consent.tag_unmapped",
                    category="consent",
                    severity="informational",
                    confidence="unverified",
                    title=f"Tracking requests to {host} are not mapped to a vendor",
                    message=(
                        f"{len(hits)} tracking request(s) went to {host}, which no tag declaration "
                        "or vendor rule covers, so they could not be checked against vendor consent."
                    ),
                    remediation="Declare the tag in a tag map with its vendor and purposes.",
                    component=f"host:{host}",
                    detection_method="vendor attribution of observed requests",
                    evidence=_request_evidence(hits, "Unmapped request"),
                    subject=f"{url}:{host}:unmapped",
                )
            )
        return tuple(findings)

    def _record_evidence(self) -> tuple[CmpEvidence, ...]:
        record = self._record
        if record is None:
            return ()
        granted = sorted(k for k, v in record.purposes.items() if v == "granted")
        denied = sorted(k for k, v in record.purposes.items() if v == "denied")
        return (
            CmpEvidence(
                kind="consent_record",
                source="consent.v1",
                summary=(
                    f"revision {record.revision}, status {record.status}; granted: "
                    f"{', '.join(granted) or 'none'}; denied: {', '.join(denied) or 'none'}"
                ),
                value=record.consent_id,
            ),
        )


def _request_evidence(
    requests: Sequence[RequestObservation], prefix: str
) -> tuple[CmpEvidence, ...]:
    return tuple(
        CmpEvidence(
            kind="network",
            source="network",
            summary=f"{prefix}: {item.host} ({item.phase})",
            value=item.url,
            timestamp=item.timestamp,
        )
        for item in list(requests)[:_REPORTED_REQUEST_LIMIT]
    )


def requests_from_report(report: Mapping[str, Any]) -> tuple[RequestObservation, ...]:
    """Rebuild request observations from a saved ``cmp audit --format json``."""
    items = report.get("requests")
    if not isinstance(items, list):
        raise ValueError('report has no "requests" list')
    result = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        result.append(
            RequestObservation(
                url=str(item.get("url", "")),
                method=str(item.get("method", "")),
                category=str(item.get("category", "other")),
                phase=str(item.get("phase", "initial")),
                host=str(item.get("host", "")),
                timestamp=float(item.get("timestamp", 0.0) or 0.0),
                network_pattern=str(item.get("network_pattern", "")),
                resource_type=str(item.get("resource_type", "")),
            )
        )
    return tuple(result)
