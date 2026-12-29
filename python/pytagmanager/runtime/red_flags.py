"""Red flags: tagging errors that are wrong on sight, with the data around
them.

Each finding's evidence carries what is needed to act without re-running
the audit: which scripts loaded the tags (`gtm.js` / `gtag/js` requests),
the hits per id and their events, and when they fired relative to the page
load.

* `redflag.multiple_measurement_ids` (high): one page sends to several GA4
  measurement ids (G-). Each property counts the visit, and reports
  disagree. GA4's unified Google tag (gtag.js / GTM's Google tag, ids G- or
  GT-) normally carries one GA4 property plus its Google Ads (AW-) and
  Floodlight (DC-) destinations; those are not counted here. The evidence
  shows which Google tag or container loads each id.
* `redflag.multiple_gtm_containers` (medium) / `redflag.container_loaded_twice` (high)
* `redflag.gtag_and_gtm_same_id` (high): a hard-coded gtag.js snippet and a
  GTM tag both configure the same id (two page_views per load).
* `redflag.multiple_page_views` (high): one id gets more than one page_view
  in a single load without a URL change (no SPA navigation).
* `redflag.legacy_universal_analytics` (high): Universal Analytics code
  still sending (UA-, analytics.js `/collect` v=1). UA is no longer a valid
  analytics setup: Google stopped processing its data, so these requests
  are dead weight and a sign the template was never cleaned up after the
  move to GA4.
* `redflag.debug_in_production` (medium): hits with debug mode on; they
  land in DebugView and are excluded from reports.
* `redflag.test_event_in_production` (medium): event names like `test`,
  `TEST...`, `debug`, `tmp`.
* `redflag.datalayer_overwritten` (high): `dataLayer = [...]` after GTM
  started: pushes before it are lost and GTM may stop listening.
* `redflag.container_failed` (high): the GTM / gtag script request failed.
* `redflag.undefined_values` (medium): parameters sent with the literal
  text `undefined`, `null`, `NaN` or `[object Object]`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from pytagmanager.providers.google import container_id, loads_google_tag
from pytagmanager.runtime.tag_timeline import TimelineEntry

_TEST_EVENT = re.compile(r"^(test|tst|debug|tmp|temp|dummy|sample)|test", re.IGNORECASE)
_BAD_VALUE = {"undefined", "null", "nan", "[object object]"}


def _scripts(requests: Sequence[str]) -> dict[str, list[str]]:
    """{"gtm": [container ids...], "gtag": [ids...]} from requests, with
    repeats (a container loaded twice appears twice)."""
    out: dict[str, list[str]] = {"gtm": [], "gtag": []}
    for u in requests:
        s = urlsplit(u)
        q = dict(parse_qsl(s.query))
        if container := container_id(u):
            out["gtm"].append(container)
        elif s.path.endswith("/gtag/js") and q.get("id"):
            out["gtag"].append(q["id"])
    return out


def check(
    entries: Sequence[TimelineEntry],
    requests: Sequence[str] = (),
    failed_requests: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    start = min((e.t for e in entries), default=0)

    def add(rule, severity, message, fix, evidence, tag_id=None):
        findings.append(
            {
                "rule": rule,
                "severity": severity,
                "tag_id": tag_id,
                "message": message,
                "fix": fix,
                "evidence": evidence,
            }
        )

    scripts = _scripts(requests)
    ga4 = [e for e in entries if e.kind == "ga4"]
    per_id: dict[str, dict[str, Any]] = {}
    for e in ga4:
        d = per_id.setdefault(
            e.data["tag_id"], {"hits": 0, "events": {}, "first_ms": e.t - start, "via": set()}
        )
        d["hits"] += 1
        d["events"][e.data["event"]] = d["events"].get(e.data["event"], 0) + 1
        d["via"].add(e.data.get("via", "direct"))
    context = {
        "gtm_containers": scripts["gtm"],
        "gtag_scripts": scripts["gtag"],
        "ids": {
            t: {
                "hits": d["hits"],
                "events": d["events"],
                "first_hit_ms": d["first_ms"],
                "via": sorted(d["via"]),
                "loaded_by_gtag_js": t.split(":", 1)[1] in scripts["gtag"],
            }
            for t, d in sorted(per_id.items())
        },
    }

    ids = sorted(t for t in per_id if t.startswith("ga4:"))
    if len(ids) > 1:
        add(
            "redflag.multiple_measurement_ids",
            "high",
            f"This page sends to {len(ids)} GA4 measurement ids ({', '.join(i.split(':', 1)[1] for i in ids)}): "
            "every visit is counted in each property, and the properties will not agree.",
            "Keep one GA4 measurement id per site in one Google tag (plus a deliberate roll-up, if any); remove "
            "the tags or gtag.js snippets that load the others. The evidence lists which Google tag or "
            "container loads each id.",
            context,
        )

    unique = sorted(set(scripts["gtm"]))
    twice = sorted({c for c in scripts["gtm"] if scripts["gtm"].count(c) > 1})
    if twice:
        add(
            "redflag.container_loaded_twice",
            "high",
            f"GTM container {', '.join(twice)} is loaded more than once: every tag in it fires twice.",
            "Remove the duplicate container snippet (often one in the template and one from a plugin).",
            {"gtm_containers": scripts["gtm"]},
        )
    elif len(unique) > 1:
        add(
            "redflag.multiple_gtm_containers",
            "medium",
            f"{len(unique)} GTM containers load on this page ({', '.join(unique)}).",
            "Make sure the containers do not both send the same events (compare their tags).",
            {"gtm_containers": unique, "ids": context["ids"]},
        )

    for gid in sorted(set(scripts["gtag"])):
        tag = f"ga4:{gid}"
        if (
            gid.startswith("G-")
            and unique
            and per_id.get(tag, {}).get("events", {}).get("page_view", 0) > 1
        ):
            add(
                "redflag.gtag_and_gtm_same_id",
                "high",
                f"{gid} is loaded by a hard-coded gtag.js snippet and sends {per_id[tag]['events']['page_view']} "
                "page_views with GTM also on the page: the snippet and a GTM tag both configure it.",
                "Remove the hard-coded gtag snippet, or the GTM Google tag for this id.",
                {"id": gid, "gtm_containers": unique, "events": per_id[tag]["events"]},
                tag_id=tag,
            )

    url_changes = sum(1 for e in entries if e.kind == "url" and e.data.get("via") != "load")
    for tag, d in sorted(per_id.items()):
        views = d["events"].get("page_view", 0)
        if views > 1 + url_changes and not any(
            f["rule"] == "redflag.gtag_and_gtm_same_id" and f["tag_id"] == tag for f in findings
        ):
            add(
                "redflag.multiple_page_views",
                "high",
                f"{tag} received {views} page_views in one page load (URL changes: {url_changes}): pageviews "
                "double and engagement per page halves.",
                "Find the second page_view (a Google tag plus a GA4 event tag named page_view, or send_page_view "
                "left on in a config tag).",
                {"page_views": views, "url_changes": url_changes, "events": d["events"]},
                tag_id=tag,
            )

    ua = sorted(
        {e.data["tag_id"] for e in entries if e.kind == "ua"}
        | {
            f"ua:{dict(parse_qsl(urlsplit(u).query)).get('tid', '?')}"
            for u in requests
            if re.search(r"google-analytics\.com/(r/|j/)?collect\?", u) and "v=1" in u
        }
    )
    if ua:
        add(
            "redflag.legacy_universal_analytics",
            "high",
            f"Universal Analytics code is still sending ({', '.join(ua)}). UA is no longer valid: Google stopped "
            "processing its data, so every request is wasted and the page still carries pre-GA4 code.",
            "Remove the UA tags (and analytics.js) from the container and the page templates.",
            {"ua": ua},
        )

    debug = sorted(
        {
            e.data["tag_id"]
            for e in ga4
            if str(e.data["params"].get("_dbg")) == "1"
            or str(e.data["params"].get("ep.debug_mode", "")).lower() in ("1", "true")
        }
    )
    if debug:
        add(
            "redflag.debug_in_production",
            "medium",
            f"{', '.join(debug)} send hits with debug mode on: they go to DebugView and are left out of reports.",
            "Turn debug_mode off outside preview (set it only when the GTM preview cookie is present).",
            {"tags": debug},
        )

    tests = sorted(
        {(e.data["tag_id"], e.data["event"]) for e in ga4 if _TEST_EVENT.search(e.data["event"])}
    )
    if tests:
        add(
            "redflag.test_event_in_production",
            "medium",
            f"Test-like events reach production: {', '.join(f'{t} {ev}' for t, ev in tests[:6])}.",
            "Remove the test tags, or send them to a test property.",
            {"events": [{"tag": t, "event": ev} for t, ev in tests]},
        )

    resets = [e for e in entries if e.kind == "datalayer_reset" and e.data.get("after_gtm_start")]
    if resets:
        add(
            "redflag.datalayer_overwritten",
            "high",
            f"The dataLayer was replaced (dataLayer = [...]) after GTM started, dropping {resets[0].data.get('lost')} "
            "earlier entries; GTM may no longer see later pushes.",
            "Initialise with `window.dataLayer = window.dataLayer || []` everywhere.",
            {"resets": len(resets), "at_ms": [e.t - start for e in resets]},
        )

    failed = [f for f in failed_requests if loads_google_tag(f.get("url", ""))]
    if failed:
        add(
            "redflag.container_failed",
            "high",
            f"The tag manager script failed to load ({failed[0].get('error')}): no tag in it fires.",
            "Check the container id, the CSP and any first-party serving path.",
            {"failed": failed[:5]},
        )

    bad = sorted(
        {
            (e.data["tag_id"], k)
            for e in ga4
            for k, v in e.data["params"].items()
            if (k.startswith(("ep.", "epn.", "up.")) or k in ("dt", "cu", "uid"))
            and str(v).strip().lower() in _BAD_VALUE
        }
    )
    if bad:
        add(
            "redflag.undefined_values",
            "medium",
            f"Parameters sent as 'undefined'/'null': {', '.join(f'{t} {k}' for t, k in bad[:6])}.",
            "Fix the variables behind them (dataLayer path, timing) or leave them out when empty.",
            {"parameters": [{"tag": t, "parameter": k} for t, k in bad]},
        )
    return findings
