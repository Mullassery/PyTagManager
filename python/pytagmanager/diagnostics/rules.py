"""Rule-based diagnostic engine (spec section 9). Deterministic by design --
no LLM dependency -- so `pytagmanager diagnose` works with zero external
credentials beyond what's needed to observe the browser. Every rule is a
small `(TrackingJourney, DiagnosticContext) -> Optional[Diagnosis]`
callable registered in `REGISTRY`, mirroring `export/base.py`'s
`EXPORTERS` registry pattern.

`diagnose_journey` runs every rule and returns every match (a journey can
have more than one simultaneous issue, e.g. a PII leak *and* an event-name
mismatch); `primary_diagnosis` picks the most severe one for the journey's
single-line headline in reporting.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from pytagmanager.analytics_api.models import GtmTag, GtmTrigger
from pytagmanager.correlation.journey import TrackingJourney
from pytagmanager.diagnostics.models import Diagnosis
from pytagmanager.observability.analytics_requests import (
    AUTOMATIC_EVENTS,
    hit_signature,
    hits_named,
    pushed_values,
    request_failure,
    request_hits,
    same_value,
    sendable_values,
    sent_values,
)
from pytagmanager.observability.events import TrackingEvent, is_sensitive_key
from pytagmanager.observability.scenario import Expectation
from pytagmanager.observability.state import StateDiff
from pytagmanager.recommend.models import TrackingRecommendation

_SEVERITY_RANK = {"critical": 3, "warning": 2, "unknown": 1, "healthy": 0}

# Minimum gap between a business event firing and a correlated StateDiff's
# "after" snapshot to call it a timing-class delay rather than ordinary
# Playwright IPC/capture overhead (typically tens of ms).
_TIMING_DELAY_THRESHOLD_SECONDS = 0.2

# Content-pattern PII detection (distinct from events.py's key-name-based
# redact_payload): catches PII leaking through innocuously-named fields,
# e.g. an email address passed as a "search_term" parameter.
_PII_PATTERNS = {
    "email": re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"),
    "credit_card": re.compile(r"\b(?:\d[ -]?){13,16}\b"),
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "phone": re.compile(r"\b\d{3}[-.]?\d{3}[-.]?\d{4}\b"),
}


def _normalize_selector(selector: str) -> str:
    return selector.replace("'", '"')


@dataclass
class DiagnosticContext:
    """Bundles the "what should happen" side of a diagnosis: hand-authored
    scenario expectations, and/or live GTM/GA4 config. All fields are
    optional -- rules that need a piece of context they weren't given
    simply don't fire rather than guessing.
    """

    # Keyed by the *selector* of the interaction that starts a scenario
    # (`journey.anchor_selector`), not by business_event -- business_event
    # is inferred from the observed runtime event, so it's exactly the
    # wrong key when what we're checking is whether that name is correct.
    expectations_by_selector: dict[str, list[Expectation]] = field(default_factory=dict)
    gtm_triggers: list[GtmTrigger] | None = None
    gtm_tags: list[GtmTag] | None = None
    ga4_ingestion: dict[str, bool | None] = field(
        default_factory=dict
    )  # event_name -> was_ingested
    # Every StateDiff observed this run (session.py's per-scenario-step
    # diffs, which now carry a `selector` -- see observability/state.py).
    # Phase 1.8's timing-delay rule joins a journey back to the StateDiff
    # that happened alongside it via this list, not a dict, since the same
    # selector can be exercised more than once in a session.
    state_diffs: list[StateDiff] = field(default_factory=list)
    # Whether any audited page loaded or sent anything for a GA4 property.
    # None: not known, so GA4 is assumed to be expected.
    ga4_seen: bool | None = None

    def __post_init__(self) -> None:
        # CSS attribute selectors are quote-style-agnostic
        # ([data-testid='x'] == [data-testid="x"]), but agent.js's
        # describeSelector() always emits double quotes while a
        # hand-authored scenario YAML might use either -- normalize both
        # sides of the lookup so they always compare equal.
        self.expectations_by_selector = {
            _normalize_selector(k): v for k, v in self.expectations_by_selector.items()
        }

    def state_diff_for_journey(self, journey: TrackingJourney) -> StateDiff | None:
        """The StateDiff whose selector matches this journey's anchor
        interaction and whose `before_timestamp` is closest to the
        journey's start time -- a best-effort join, not a guaranteed exact
        match, when the same selector was exercised more than once in one
        session (see `observability/state.py`'s StateDiff docstring)."""
        selector = journey.anchor_selector
        if not selector:
            return None
        normalized = _normalize_selector(selector)
        candidates = [
            d
            for d in self.state_diffs
            if d.selector and _normalize_selector(d.selector) == normalized
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda d: abs(d.before_timestamp - journey.start_time))

    def expected_datalayer_event(self, selector: str | None) -> str | None:
        """The exact event name a hand-authored scenario asserts, or None.
        Deliberately does NOT include `any_datalayer_event` expectations --
        those are auto-derived best guesses, not real predictions of the
        literal name, so they must never drive an exact-match comparison
        (see `expects_any_datalayer_event` for the weaker "some event
        fired" check auto-discovery actually wants).
        """
        if not selector:
            return None
        for expectation in self.expectations_by_selector.get(_normalize_selector(selector), []):
            if expectation.kind == "datalayer_event":
                return expectation.value
        return None

    def expects_any_datalayer_event(self, selector: str | None) -> bool:
        if not selector:
            return False
        return any(
            expectation.kind in ("datalayer_event", "any_datalayer_event")
            for expectation in self.expectations_by_selector.get(_normalize_selector(selector), [])
        )

    def ga4_ingested(self, event_name: str) -> bool | None:
        return self.ga4_ingestion.get(event_name)


def _first_event_name(journey: TrackingJourney, event_type: str) -> str | None:
    events = journey.events_of_type(event_type)
    return events[0].event_name or None if events else None


def _normalize(name: str) -> str:
    return re.sub(r"[_\-\s]", "", name.lower())


def _find_trigger_by_event(name: str, triggers: list[GtmTrigger]) -> GtmTrigger | None:
    return next((t for t in triggers if t.event_name == name), None)


def _find_closest_trigger(name: str, triggers: list[GtmTrigger]) -> GtmTrigger | None:
    normalized = _normalize(name)
    return next(
        (
            t
            for t in triggers
            if t.event_name and _normalize(t.event_name) == normalized and t.event_name != name
        ),
        None,
    )


def rule_spa_navigation_missing_pageview(
    journey: TrackingJourney, ctx: DiagnosticContext
) -> Diagnosis | None:
    route_changes = journey.events_of_type("route_change")
    if not route_changes:
        return None
    pageviews = [
        e
        for e in journey.events_of_type("datalayer_push")
        if "page_view" in (e.event_name or "").lower()
    ]
    if pageviews:
        return None
    return Diagnosis(
        severity="critical",
        root_cause="spa_navigation_missing_pageview",
        message="SPA navigation occurred without the expected page-view tracking event.",
        rule_name="spa_navigation_missing_pageview",
        details={"route": route_changes[0].payload.get("url", "")},
        confidence="Highly likely",
    )


def rule_missing_datalayer_event(
    journey: TrackingJourney, ctx: DiagnosticContext
) -> Diagnosis | None:
    if not ctx.expects_any_datalayer_event(journey.anchor_selector):
        return None
    if journey.stage_present("datalayer"):
        return None
    expected = ctx.expected_datalayer_event(journey.anchor_selector)
    return Diagnosis(
        severity="critical",
        root_cause="missing_datalayer_event",
        message="User interaction occurred but the application did not generate the expected dataLayer event.",
        rule_name="missing_datalayer_event",
        details={"expected_event": expected} if expected else {},
        confidence="Confirmed",
    )


def rule_event_name_mismatch(journey: TrackingJourney, ctx: DiagnosticContext) -> Diagnosis | None:
    observed = _first_event_name(journey, "datalayer_push")
    if not observed:
        return None

    expected = ctx.expected_datalayer_event(journey.anchor_selector)
    if expected and observed != expected:
        return Diagnosis(
            severity="critical",
            root_cause="event_name_mismatch",
            message=f"Runtime dataLayer event '{observed}' does not match the expected event name '{expected}'.",
            rule_name="event_name_mismatch",
            details={"runtime_event": observed, "expected_event": expected},
            confidence="Confirmed",
        )

    if ctx.gtm_triggers is not None and _find_trigger_by_event(observed, ctx.gtm_triggers) is None:
        closest = _find_closest_trigger(observed, ctx.gtm_triggers)
        if closest is not None:
            return Diagnosis(
                severity="critical",
                root_cause="gtm_trigger_mismatch",
                message=(
                    f"GTM trigger event name does not match the runtime dataLayer event. "
                    f"Runtime: '{observed}'. GTM trigger '{closest.name}' expects: '{closest.event_name}'."
                ),
                rule_name="event_name_mismatch",
                details={
                    "runtime_event": observed,
                    "configured_event": closest.event_name,
                    "affected_trigger": closest.name,
                },
                confidence="Highly likely",
            )
    return None


def rule_api_call_without_tracking_event(
    journey: TrackingJourney, ctx: DiagnosticContext
) -> Diagnosis | None:
    """Site-Wide QA spec section 4: '/cart API succeeds -> cart UI changes
    -> add_to_cart event absent' should be flagged as a potential tracking
    gap. Deliberately narrow: only fires when this interaction's selector
    has an explicit expectation (scenario-authored or auto-derived from a
    static recommendation) -- an app makes many API calls that were never
    meant to be tracked, and flagging all of them would be pure noise
    (the spec explicitly warns against assuming every API call implies a
    tracking event).
    """
    api_calls = journey.events_of_type("api_call")
    if not api_calls or journey.stage_present("datalayer") or journey.stage_present("gtm"):
        return None
    if not ctx.expects_any_datalayer_event(journey.anchor_selector):
        return None
    expected = ctx.expected_datalayer_event(journey.anchor_selector)
    details = {"url": api_calls[0].payload.get("url", "")}
    if expected:
        details["expected_event"] = expected
    return Diagnosis(
        severity="warning",
        root_cause="api_call_without_tracking_event",
        message="An application API call completed but no corresponding dataLayer event was generated.",
        rule_name="api_call_without_tracking_event",
        details=details,
        confidence="Possible",
    )


def rule_gtm_tag_not_executed(journey: TrackingJourney, ctx: DiagnosticContext) -> Diagnosis | None:
    observed = _first_event_name(journey, "datalayer_push")
    if not observed or ctx.gtm_triggers is None or ctx.gtm_tags is None:
        return None
    trigger = _find_trigger_by_event(observed, ctx.gtm_triggers)
    if trigger is None:
        return None
    matching_tags = [t for t in ctx.gtm_tags if trigger.trigger_id in t.firing_trigger_ids]
    if not matching_tags or _ga4_requests(journey) or journey.stage_present("gtm"):
        return None
    return Diagnosis(
        severity="critical",
        root_cause="gtm_tag_not_executed",
        message="dataLayer event was generated but the expected GTM tag did not execute.",
        rule_name="gtm_tag_not_executed",
        details={"event": observed, "affected_tags": [t.name for t in matching_tags]},
        confidence="Highly likely",
    )


def _consent_denied(journey: TrackingJourney) -> bool:
    return any(
        "denied" in str(value).lower()
        for event in journey.events_of_type("consent_change")
        for value in event.payload.values()
    )


def _ga4_requests(journey: TrackingJourney) -> list[TrackingEvent]:
    """The journey's requests that carry GA4 hits, delivered or not."""
    return [e for e in journey.events_of_type("network_request") if request_hits(e)]


def _tracked_by_another_vendor(journey: TrackingJourney, ctx: DiagnosticContext) -> bool:
    """The site shows no sign of GA4, and this interaction did reach
    another analytics or advertising vendor."""
    return ctx.ga4_seen is False and any(
        request_failure(e) is None for e in journey.events_of_type("vendor_request")
    )


def rule_missing_analytics_request(
    journey: TrackingJourney, ctx: DiagnosticContext
) -> Diagnosis | None:
    if not (journey.stage_present("datalayer") or journey.stage_present("gtm")):
        return None
    observed = _first_event_name(journey, "datalayer_push") or journey.business_event
    if not _ga4_requests(journey):
        if _consent_denied(journey) or _tracked_by_another_vendor(journey, ctx):
            # A denied consent is explained by rule_consent_blocking;
            # reporting both would be a redundant pair of warnings for the
            # same underlying symptom.
            return None
        if ctx.ga4_seen is False:
            return Diagnosis(
                severity="warning",
                root_cause="missing_ga4_request",
                message="An event was generated but no GA4 request was observed, and no page loaded GA4. "
                "This is expected if the site uses another analytics tool.",
                rule_name="missing_analytics_request",
                details={"event": observed, "ga4_seen": False},
                confidence="Possible",
            )
        return Diagnosis(
            severity="warning",
            root_cause="missing_ga4_request",
            message="An event was generated but no corresponding GA4 network request was observed.",
            rule_name="missing_analytics_request",
            details={"event": observed},
            confidence="Confirmed",
        )
    if not journey.stage_present("network"):
        return None  # rule_analytics_request_failed explains it
    ingested = ctx.ga4_ingested(observed)
    if ingested is False:
        return Diagnosis(
            severity="warning",
            root_cause="ga4_ingestion_not_confirmed",
            message="A GA4 request was sent, but GA4's realtime report does not show it was received.",
            rule_name="missing_analytics_request",
            details={"event": observed},
            confidence="Highly likely",
        )
    return None


def _hit_key(hit: dict) -> tuple[str, str]:
    return (str(hit["params"].get("tid", "")), hit["event"])


def rule_analytics_request_failed(
    journey: TrackingJourney, ctx: DiagnosticContext
) -> Diagnosis | None:
    """GA4 hits that were blocked or failed and that no other request
    delivered (a retry that succeeded is not a loss)."""
    requests = _ga4_requests(journey)
    delivered = {
        _hit_key(hit) for r in requests if request_failure(r) is None for hit in request_hits(r)
    }
    lost: set[str] = set()
    errors: set[str] = set()
    for request in requests:
        error = request_failure(request)
        names = {h["event"] for h in request_hits(request) if _hit_key(h) not in delivered}
        if error and names:
            lost |= names
            errors.add(error)
    if not errors:
        return None
    return Diagnosis(
        severity="warning",
        root_cause="ga4_request_failed",
        message="A GA4 request was sent but it was blocked or failed, so its data never arrived.",
        rule_name="analytics_request_failed",
        details={"events": sorted(lost), "errors": sorted(errors)},
        confidence="Confirmed",
    )


def rule_duplicate_analytics_request(
    journey: TrackingJourney, ctx: DiagnosticContext
) -> Diagnosis | None:
    """The same GA4 event sent more than once for one action. Different
    events are not duplicates, and neither are failed attempts."""
    by_event: dict[str, list[dict]] = {}
    for request in _ga4_requests(journey):
        if request_failure(request) is None:
            for hit in request_hits(request):
                by_event.setdefault(hit["event"], []).append(hit)
    repeated = {name: hits for name, hits in by_event.items() if len(hits) > 1}
    if not repeated:
        return None
    # An identical hit to the same property is certainly a duplicate. The
    # same event with other values, or to a second property, may be meant.
    identical = any(
        len({(_hit_key(h), hit_signature(h["params"])) for h in hits}) < len(hits)
        for hits in repeated.values()
    )
    return Diagnosis(
        severity="warning",
        root_cause="duplicate_analytics_request",
        message="Possible duplicate analytics implementation: the same GA4 event was sent more than once "
        "for one business action.",
        rule_name="duplicate_analytics_request",
        details={
            "request_count": sum(len(hits) for hits in repeated.values()),
            "events": sorted(repeated),
        },
        confidence="Confirmed" if identical else "Possible",
    )


def rule_duplicate_datalayer_event(
    journey: TrackingJourney, ctx: DiagnosticContext
) -> Diagnosis | None:
    pushes = [
        e
        for e in journey.events_of_type("datalayer_push")
        if e.event_name == journey.business_event
    ]
    if len(pushes) <= 1:
        return None
    return Diagnosis(
        severity="warning",
        root_cause="duplicate_datalayer_event",
        message="Possible duplicate application event: the same dataLayer event fired more than once for one action.",
        rule_name="duplicate_datalayer_event",
        details={"push_count": len(pushes)},
        confidence="Confirmed",
    )


def rule_consent_blocking(journey: TrackingJourney, ctx: DiagnosticContext) -> Diagnosis | None:
    if _ga4_requests(journey) or not journey.stage_present("datalayer"):
        return None
    if not _consent_denied(journey) or _tracked_by_another_vendor(journey, ctx):
        return None
    return Diagnosis(
        severity="warning",
        root_cause="consent_blocked",
        message="Tag execution may have been prevented by consent configuration.",
        rule_name="consent_blocking",
        details={},
        confidence="Possible",
    )


def rule_js_error_blocking(journey: TrackingJourney, ctx: DiagnosticContext) -> Diagnosis | None:
    if not ctx.expects_any_datalayer_event(journey.anchor_selector) or journey.stage_present(
        "datalayer"
    ):
        return None
    errors = journey.events_of_type("js_error")
    if not errors:
        return None
    return Diagnosis(
        severity="critical",
        root_cause="js_error_blocking",
        message="Tracking event may have been prevented by a JavaScript error.",
        rule_name="js_error_blocking",
        details={"errors": [e.payload.get("message", "") for e in errors]},
        confidence="Possible",
    )


def _hits_for_push(journey: TrackingJourney, push: TrackingEvent) -> list[dict]:
    """The hits to compare a push with: those of the same name or, when a
    tag renames the event, the journey's other business hits."""
    requests = _ga4_requests(journey)
    named = hits_named(requests, push.event_name) if push.event_name else []
    return named or [
        h for r in requests for h in request_hits(r) if h["event"] not in AUTOMATIC_EVENTS
    ]


def rule_parameter_loss(journey: TrackingJourney, ctx: DiagnosticContext) -> Diagnosis | None:
    pushes = journey.events_of_type("datalayer_push")
    if not pushes:
        return None
    hits = _hits_for_push(journey, pushes[0])
    if not hits:
        return None
    # "items" is a structured ecommerce array, not a scalar that flows
    # through GA4 hit query params the same way -- it's validated
    # separately by rule_ecommerce_missing_parameters, not here.
    received = {key for hit in hits for key in sent_values(hit["params"])}
    missing = set(sendable_values(pushes[0].payload)) - received
    if not missing:
        return None
    return Diagnosis(
        severity="warning",
        root_cause="parameter_loss",
        message="A tracking parameter was present upstream (dataLayer) but missing from the analytics request.",
        rule_name="parameter_loss",
        details={"missing_parameters": sorted(missing)},
        confidence="Possible",
    )


def rule_parameter_altered(journey: TrackingJourney, ctx: DiagnosticContext) -> Diagnosis | None:
    """A parameter that reached GA4 with a different value than the push of
    the same event. Values are reported for numbers only: text may hold
    personal data."""
    pushes = [p for p in journey.events_of_type("datalayer_push") if p.event_name]
    requests = _ga4_requests(journey)
    altered: dict[str, dict] = {}
    for push in pushes:
        # With several pushes of one event, which hit belongs to which push
        # is unknown.
        if sum(p.event_name == push.event_name for p in pushes) > 1:
            continue
        for hit in hits_named(requests, push.event_name):
            sent = sent_values(hit["params"])
            for key, value in sendable_values(push.payload).items():
                if key not in sent or is_sensitive_key(key) or same_value(value, sent[key]):
                    continue
                numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
                altered[key] = {"pushed": value, "sent": sent[key]} if numeric else {}
    if not altered:
        return None
    return Diagnosis(
        severity="warning",
        root_cause="parameter_altered",
        message="A tracking parameter reached GA4 with a different value than the dataLayer had: "
        f"{', '.join(sorted(altered))}.",
        rule_name="parameter_altered",
        details={"altered_parameters": altered},
        confidence="Highly likely",
    )


# Required GA4 ecommerce parameters per event (spec section 9's Ecommerce
# Audit) -- deliberately only the fields whose *absence* is unambiguous
# evidence of a broken implementation regardless of the site's specific
# catalog/checkout shape; item-level fields (item_id/item_name/quantity/
# price) live inside `items[]` and aren't separately validated here since
# their shape varies too much to check generically without false positives.
_ECOMMERCE_REQUIRED_PARAMS = {
    "view_item": {"items", "currency", "value"},
    "view_item_list": {"items"},
    "add_to_cart": {"items", "currency", "value"},
    "remove_from_cart": {"items", "currency", "value"},
    "begin_checkout": {"items", "currency", "value"},
    "add_shipping_info": {"items", "currency", "value"},
    "add_payment_info": {"items", "currency", "value"},
    "purchase": {"transaction_id", "items", "currency", "value"},
}


def rule_ecommerce_missing_parameters(
    journey: TrackingJourney, ctx: DiagnosticContext
) -> Diagnosis | None:
    pushes = journey.events_of_type("datalayer_push")
    if not pushes:
        return None
    push = pushes[0]
    required = _ECOMMERCE_REQUIRED_PARAMS.get(push.event_name)
    if not required:
        return None
    present = {k for k, v in pushed_values(push.payload).items() if v not in (None, "", [])}
    missing = required - present
    if not missing:
        return None
    return Diagnosis(
        severity="warning",
        root_cause="ecommerce_missing_parameters",
        message=f"'{push.event_name}' is missing required ecommerce parameter(s): {', '.join(sorted(missing))}.",
        rule_name="ecommerce_missing_parameters",
        details={"event": push.event_name, "missing_parameters": sorted(missing)},
        confidence="Confirmed",
    )


def rule_timing_delay(journey: TrackingJourney, ctx: DiagnosticContext) -> Diagnosis | None:
    """Phase 1.8 item 4 (docs/VISION.md §7): a variable can be available at
    load but not before the trigger that needed it, or become available
    only some time *after* that trigger already fired -- a distinct,
    timing-class failure from a plain missing-data failure. Evidence: the
    StateDiff correlated to this journey (via
    `DiagnosticContext.state_diff_for_journey`) shows new
    cookie/storage/dataLayer state whose "after" snapshot was captured
    more than `_TIMING_DELAY_THRESHOLD_SECONDS` after this journey's
    dataLayer event actually fired. Deliberately "Possible" confidence,
    not higher: the gap includes real Playwright IPC/capture overhead, not
    just in-page timing, so this is suggestive evidence, not proof.
    """
    push_events = journey.events_of_type("datalayer_push")
    if not push_events:
        return None
    diff = ctx.state_diff_for_journey(journey)
    if diff is None:
        return None
    changed_keys = sorted(
        diff.cookies_added
        + diff.local_storage_added
        + diff.session_storage_added
        + diff.new_data_layer_events
    )
    if not changed_keys:
        return None
    delay = diff.after_timestamp - push_events[0].timestamp
    if delay <= _TIMING_DELAY_THRESHOLD_SECONDS:
        return None
    return Diagnosis(
        severity="warning",
        root_cause="timing_delay",
        message=(
            f"Runtime state ({', '.join(changed_keys[:5])}) was still changing "
            f"{delay * 1000:.0f}ms after the '{journey.business_event}' event fired -- data this "
            "trigger depends on may not have been ready in time."
        ),
        rule_name="timing_delay",
        details={"delay_ms": round(delay * 1000, 1), "changed_keys": changed_keys},
        confidence="Possible",
    )


def rule_pii_leak(journey: TrackingJourney, ctx: DiagnosticContext) -> Diagnosis | None:
    """Content-pattern PII scan over dataLayer/network payload *values*
    (not just key names -- see events.redact_payload for the key-based
    denylist this complements). Inspired by ObservePoint's PII Detection
    feature: catches PII leaking through innocuously-named fields.
    """
    findings = []
    for event in journey.observations:
        if event.event_type not in ("datalayer_push", "network_request"):
            continue
        for value in _flatten_values(event.payload):
            for pii_type, pattern in _PII_PATTERNS.items():
                if pattern.search(str(value)):
                    findings.append(pii_type)
    if not findings:
        return None
    return Diagnosis(
        severity="warning",
        root_cause="pii_leak_detected",
        message="Tracking payload appears to contain personally identifiable information.",
        rule_name="pii_leak",
        details={"pii_types": sorted(set(findings))},
        confidence="Possible",
    )


def _flatten_values(payload) -> list[str]:
    values: list[str] = []
    if isinstance(payload, dict):
        for v in payload.values():
            values.extend(_flatten_values(v))
    elif isinstance(payload, (list, tuple)):
        for v in payload:
            values.extend(_flatten_values(v))
    elif payload is not None:
        values.append(payload)
    return values


REGISTRY: list[Callable[[TrackingJourney, DiagnosticContext], Diagnosis | None]] = [
    rule_spa_navigation_missing_pageview,
    rule_missing_datalayer_event,
    rule_api_call_without_tracking_event,
    rule_event_name_mismatch,
    rule_gtm_tag_not_executed,
    rule_missing_analytics_request,
    rule_analytics_request_failed,
    rule_duplicate_analytics_request,
    rule_duplicate_datalayer_event,
    rule_consent_blocking,
    rule_js_error_blocking,
    rule_parameter_loss,
    rule_parameter_altered,
    rule_ecommerce_missing_parameters,
    rule_timing_delay,
    rule_pii_leak,
]


def diagnose_journey(journey: TrackingJourney, ctx: DiagnosticContext) -> list[Diagnosis]:
    return [d for rule in REGISTRY if (d := rule(journey, ctx)) is not None]


def primary_diagnosis(diagnoses: list[Diagnosis]) -> Diagnosis:
    if not diagnoses:
        return Diagnosis.healthy()
    return max(diagnoses, key=lambda d: _SEVERITY_RANK.get(d.severity, 0))


def find_untested_recommendations(
    recommendations: list[TrackingRecommendation],
    journeys: list[TrackingJourney],
) -> list[TrackingRecommendation]:
    """Static candidates (`recommend.recommend_for_graph()` output) with no
    corresponding runtime journey -- i.e. the element was never exercised
    during observation. Distinct severity from the rules above: this means
    "untested," not "confirmed broken" (the element might be unreachable in
    this session, e.g. behind a modal or a later page in a flow).
    """
    tested_selectors = {
        obs.selector
        for journey in journeys
        for obs in journey.observations
        if obs.event_type in ("click", "submit", "change") and obs.selector
    }
    return [r for r in recommendations if r.selector not in tested_selectors]


def find_duplicate_purchases(journeys: list[TrackingJourney]) -> list[Diagnosis]:
    """Cross-journey ecommerce check: the same `transaction_id` appearing in
    more than one 'purchase' dataLayer push anywhere in the session is a
    strong signal of a double-fired purchase event (e.g. a confirmation
    page re-tracked on reload). Unlike every other rule, this can't be
    detected from a single journey in isolation, so it isn't in `REGISTRY`
    -- callers run it once over the full journey list, not per journey.
    """
    counts_by_transaction: dict[str, int] = {}
    for journey in journeys:
        for push in journey.events_of_type("datalayer_push"):
            if push.event_name != "purchase":
                continue
            transaction_id = push.payload.get("transaction_id")
            if transaction_id:
                counts_by_transaction[transaction_id] = (
                    counts_by_transaction.get(transaction_id, 0) + 1
                )

    return [
        Diagnosis(
            severity="critical",
            root_cause="duplicate_purchase",
            message=f"Purchase event fired {count} times for the same transaction_id.",
            rule_name="duplicate_purchase",
            details={"transaction_id": transaction_id, "count": count},
            confidence="Confirmed",
        )
        for transaction_id, count in counts_by_transaction.items()
        if count > 1
    ]
