"""One audit across the family, with one report.

    MudFish -> QuillSift -> PyTagManager -> PyTagShield     (+ Lighthouse CI)
    URLs       content      browser tags    server-side tags    performance

1. **URLs** (MudFish, through PyTagManager's crawler): which pages exist,
   and with a snapshot store, what changed since the last audit (new,
   removed, redirected, blocked, content changed). Unchanged pages are
   revalidated, not downloaded.
2. **Content** (QuillSift, optional): do the values a page shows match
   what its dataLayer sends (`pytagmanager.datacheck`)?
3. **Browser tagging** (PyTagManager): every GA4/Meta hit in order, with the
   dataLayer and storage writes around it; firing order (a tag read a value
   before it was set), duplicate values, and which path each tag takes.
4. **Server-side tagging** (PyTagShield's server-tag manifest, optional):
   tags the browser sends directly that a server-side GTM tag sends again.
5. **Security** (passive): forms that put sensitive fields in the URL
   (which tags then collect), personal data in tag hits, insecure or
   cross-site form targets, CORS with credentials, missing CSP / frame /
   HSTS headers, cookie flags, mixed content. No attack traffic is sent.
6. **Performance** (Lighthouse CI, optional): repeated Lighthouse runs on
   the audited pages, with medians, run-to-run spread and budgets, so the
   cost of the tags is in the same report.
7. **SEO**: head-level checks from the rendered HTML; content checks (thin
   pages, duplicate content, images without alt) from QuillSift's content
   parse, when it is installed.

The browser stage also renders each page at several viewports (desktop,
tablet, mobile by default when `viewports` is given) and probes the
interactive elements: tags that fire at one size and not another, CTAs
hidden or covered at a size, elements in shadow DOM or iframes that GTM
cannot see. Order and confirmation pages get their own checks: purchase
sent, complete, and not sent again on reload.

At the same severity, security findings rank first and SEO last.

Each stage that cannot run (not configured, extra not installed) is marked
`skipped` with the reason; the others still run. Every finding has the same
shape (`stage`, `rule`, `severity`, `url`, `tag_id`, `message`, `fix`,
`evidence`), so one report ranks them all. Given the previous report,
findings are marked `new` or `still_open`, and `resolved` lists the ones
that went away.

PyTagManager and PyTagShield are audit tools; neither replaces GTM.
"""

from __future__ import annotations

import datetime as _dt
import os
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from pytagmanager.overlap import check as overlap_check
from pytagmanager.overlap import client_tags_from_container
from pytagmanager.providers import summarize
from pytagmanager.runtime import tag_timeline

REPORT_SCHEMA = "pytagmanager.site_audit.v1"
STAGES = ("urls", "content", "browser", "funnel", "server", "security", "performance", "seo")
# Tie-break at equal severity: security first, SEO last.
_STAGE_PRIORITY = (
    "security",
    "funnel",
    "browser",
    "server",
    "content",
    "urls",
    "performance",
    "seo",
)
_RANK = {"high": 0, "medium": 1, "low": 2, "info": 3}

# What a page-state change means for the audit (MudFish change names).
_PAGE_STATE_FINDINGS = {
    "removed": ("medium", "The page now returns 404/410; tags on it no longer fire."),
    "redirected": ("info", "The page now redirects; its tags fire on the target page."),
    "blocked": ("info", "robots.txt now blocks the page, so this audit could not check it."),
    "unavailable": ("medium", "The page failed to load in this audit."),
    "unlinked": ("info", "The page is no longer linked from the audited pages."),
}


def _finding(
    stage: str,
    rule: str,
    severity: str,
    message: str,
    *,
    url: str | None = None,
    tag_id: str | None = None,
    fix: str = "",
    evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "stage": stage,
        "rule": rule,
        "severity": severity,
        "url": url,
        "tag_id": tag_id,
        "message": message,
        "fix": fix,
        "evidence": dict(evidence or {}),
    }


# A rerun flags a page whose median moved past these (score points, or a
# relative increase in a timing).
_REGRESSION = {"performance": 0.05, "lcp_ms": 0.2, "tbt_ms": 0.2, "cls": 0.05}


def _lighthouse_regressions(
    previous: Mapping[str, Any], results: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Lighthouse reruns with every audit (tags change without the page
    changing, so nothing is reused); this compares each page's medians with
    the previous report's. Each result gains `previous` for the report."""
    before = {
        p["url"]: p
        for p in ((previous.get("stages") or {}).get("performance") or {}).get("pages") or []
    }
    out = []
    for page in results:
        old = before.get(page["url"])
        if not old:
            continue
        page["previous"] = {
            "categories": old.get("categories", {}),
            "metrics": old.get("metrics", {}),
        }
        changes = []
        score_old, score_new = (
            old.get("categories", {}).get("performance"),
            page["categories"].get("performance"),
        )
        if (
            score_old is not None
            and score_new is not None
            and score_old - score_new >= _REGRESSION["performance"]
        ):
            changes.append(f"performance score {score_old} -> {score_new}")
        for key in ("lcp_ms", "tbt_ms"):
            a, b = old.get("metrics", {}).get(key), page["metrics"].get(key)
            if a and b is not None and (b - a) / a >= _REGRESSION[key]:
                changes.append(f"{key} {a} -> {b}")
        a, b = old.get("metrics", {}).get("cls"), page["metrics"].get("cls")
        if a is not None and b is not None and b - a >= _REGRESSION["cls"]:
            changes.append(f"cls {a} -> {b}")
        if changes:
            out.append(
                _finding(
                    "performance",
                    "lighthouse.regressed",
                    "medium",
                    "Slower than the last audit: " + "; ".join(changes) + ".",
                    url=page["url"],
                    fix="Compare the two audits' tag paths and hits for this page: a new or moved tag is the "
                    "usual cause. `perf --isolate` measures one vendor's share.",
                    evidence={
                        "before": page["previous"],
                        "after": {"categories": page["categories"], "metrics": page["metrics"]},
                    },
                )
            )
    return out


_SUBJECT_KEYS = (
    "element",
    "parameter",
    "subdomain",
    "cookie",
    "tag",
    "event",
    "kind",
    "host",
    "viewport",
    "action",
)


# The four kinds of tagging issue the report leads with.
ISSUE_TYPES = {
    "missing": "Missing tags",
    "too_many": "Too many tags",
    "conflicting": "Conflicting tags",
    "misconfigured": "Tag present but not configured",
}
_ISSUE_TYPE_RULES = {
    "missing": (
        "collection.page_untracked",
        "collection.tag_missing_on_page",
        "collection.expected_event_missing",
        "collection.hit_failed",
        "funnel.step_untracked",
        "funnel.step_event_missing",
        "order.purchase_missing",
        "rerun.tag_stopped",
        "rerun.events_stopped",
        "viewport.tag_missing",
        "interaction.not_tracked",
        "interaction.tracked_at_some_viewports",
        "coverage.region_untracked",
        "coverage.scroll_not_tracked",
        "overlap.no_server_path",
        "redflag.container_failed",
        "content.not_tracked",
    ),
    "too_many": (
        "redflag.multiple_measurement_ids",
        "redflag.multiple_gtm_containers",
        "redflag.container_loaded_twice",
        "redflag.multiple_page_views",
        "redflag.legacy_universal_analytics",
        "redflag.test_event_in_production",
        "duplicate.event_sent_twice",
        "duplicate.meta_event_twice",
        "order.purchase_on_reload",
        "data.heartbeat",
        "data.hit_volume_outlier",
        "governance.unapproved_vendor",
        "rerun.tag_added",
        "rerun.vendor_added",
    ),
    "conflicting": (
        "overlap.double_count",
        "overlap.meta_without_event_id",
        "redflag.gtag_and_gtm_same_id",
        "redflag.datalayer_overwritten",
        "duplicate.transaction_id_reused",
        "content.value_mismatch",
        "funnel.client_id_changed",
        "funnel.session_changed",
        "funnel.currency_changed",
        "funnel.item_id_changed",
        "funnel.cross_domain_without_linker",
        "funnel.payment_referrer",
        "consent.ads_with_gpc",
        "consent.ad_storage_granted_with_gpc",
    ),
    "misconfigured": (
        "order.purchase_incomplete",
        "order.read_before_set",
        "order.purchase_outside_order_page",
        "collection.event_missing_fields",
        "redflag.undefined_values",
        "redflag.debug_in_production",
        "ga4.event_name_truncated",
        "ga4.invalid_event_name",
        "ga4.limit_exceeded",
        "consent.mode_missing",
        "data.value_outlier",
        "data.negative_value",
        "data.engagement_time_outlier",
        "data.engaged_without_interaction",
        "data.high_cardinality_url",
        "privacy.pii_in_hit",
        "interaction.unstable_selector",
        "interaction.in_shadow_dom",
        "interaction.hidden_at_viewport",
        "interaction.covered",
        "interaction.cross_origin_iframe",
        "coverage.hover_only_elements",
    ),
}
_ISSUE_TYPE_RULES["misconfigured"] += (
    "trigger.css_fragile",
    "trigger.text_match",
    "trigger.class_match",
    "trigger.div_target",
    "trigger.dom_ecommerce",
    "trigger.dom_scraped_variable",
)
_ISSUE_TYPE_RULES["too_many"] += ("trigger.all_clicks", "sgtm.duplicate_tag")
_ISSUE_TYPE_RULES["missing"] += ("sgtm.no_client", "sgtm.tag_without_trigger")
_ISSUE_TYPE_RULES["misconfigured"] += ("sgtm.no_consent_check",)
_ISSUE_TYPE = {rule: kind for kind, rules in _ISSUE_TYPE_RULES.items() for rule in rules}


def issue_type(rule: str) -> str | None:
    """missing, too_many, conflicting, misconfigured; None for findings
    that are not tagging issues (security, SEO, URLs, performance)."""
    return _ISSUE_TYPE.get(rule)


def finding_key(f: Mapping[str, Any]) -> str:
    """Identity of a finding across audits: stage, rule, URL, tag, and what
    the finding is about (the element, parameter, subdomain, ...), so two
    findings of one rule on one page are told apart. Messages are not part
    of it: their counts and timings change from run to run."""
    ev = f.get("evidence") or {}
    subject = ",".join(
        f"{k}={ev[k]}" for k in _SUBJECT_KEYS if k in ev and isinstance(ev[k], (str, int))
    )
    return "|".join([*(str(f.get(k) or "") for k in ("stage", "rule", "url", "tag_id")), subject])


def run_site_audit(
    url: str,
    *,
    max_pages: int = 10,
    snapshot_store: str | os.PathLike[str] | None = None,
    web_container: Mapping[str, Any] | None = None,
    server_tags: Mapping[str, Any] | None = None,
    sgtm_container: Mapping[str, Any] | None = None,
    data_check: Mapping[str, Any] | None = None,
    previous: Mapping[str, Any] | None = None,
    respect_robots: bool = True,
    rate_limit: float | None = 1.0,
    wait_ms: int = 3000,
    urls: Sequence[str] | None = None,
    lighthouse: Mapping[str, Any] | None = None,
    viewports: Sequence[str] = ("desktop",),
    probe_interactions: bool = False,
    click: bool = False,
    order_urls: Sequence[str] = (),
    sitemap: bool = True,
    security: bool = True,
    seo: bool = True,
    consent: bool = True,
    approved_vendors: Sequence[str] | None = None,
    funnel: bool | Sequence[Mapping[str, str]] = True,
    funnel_add_to_cart: bool = False,
) -> dict[str, Any]:
    """Audits `url` across all four stages and returns the unified report
    (`pytagmanager.site_audit.v1`; render it with `render_markdown`).

    - `max_pages` caps the pages rendered and checked (rendering is the slow
      part). `urls` audits exactly these pages instead of crawling.
    - `snapshot_store`: a MudFish snapshot store, so reruns revalidate pages
      and report page changes.
    - `web_container`: a web GTM container export; its tags are checked for
      overlap together with what the pages actually sent.
    - `server_tags`: PyTagShield's `pytagshield.destinations.v1` manifest
      (`pytagshield-server --manifest --sgtm server.json`), or
      `sgtm_container`: a server-side GTM export, read with PyTagShield when
      it is installed.
    - `data_check`: `pytagmanager.datacheck.check_page_data` options (at
      least `model`); needs `pytagmanager[quillsift]`.
    - `lighthouse`: run Lighthouse CI: `{"runs": 3, "budgets":
      {"performance": 0.8, "lcp_ms": 2500}, "pages": 1}`
      (`pages` audited pages, from the start URL). Needs the Lighthouse CLI.
    - `previous`: the last report, to mark findings new / still open /
      resolved.
    - `viewports`: names from `runtime.interaction_probe.VIEWPORTS`; each
      page is rendered at each, and the first is the one the other stages
      use. With more than one (or `probe_interactions`), interactive
      elements are probed and compared. `click` also clicks the safe ones.
    - `order_urls`: order / thank-you pages to always audit (often reachable
      only after a checkout, so the crawl cannot find them). Order pages the
      crawl finds are moved to the front so the page cap never drops them;
      confirmation pages are reloaded to check the purchase is not resent.
    - `sitemap`: compare the crawl with the sitemap (URLs and subdomains it
      does not list). `security`, `seo`: run those stages.
    - `consent`: render the pages again with Global Privacy Control on and
      no consent choice, and check what advertising still fires.
    - `approved_vendors`: domains the site is allowed to send data to;
      requests to any other third party are flagged.
    - `funnel`: walk the conversion flow (home, listing, product, cart,
      checkout, the first confirmation page in `order_urls`) in one session
      and check each step's events, client and session ids, items and
      currency; a list of steps (`{"name", "goto"|"click"}`) replaces the
      discovered ones. `funnel_add_to_cart` adds an add-to-cart click (it
      changes the site's cart for that session).
    """
    started = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    findings: list[dict[str, Any]] = []
    stages: dict[str, dict[str, Any]] = {}

    # 1. URLs ---------------------------------------------------------------
    page_states: dict[str, str] = {}
    broken_links: list[dict[str, Any]] = []
    crawled_urls: list[str] = []
    if urls:
        audit_urls = list(urls)[:max_pages]
        stages["urls"] = {"status": "ran", "source": "given", "pages": len(audit_urls)}
    else:
        from pytagmanager.discovery.crawl import crawl_site

        pages = crawl_site(
            url,
            max_pages=max(max_pages * 3, max_pages),
            respect_robots=respect_robots,
            rate_limit=rate_limit,
            snapshot_store=snapshot_store,
        )
        ok = [p for p in pages if 200 <= p.status < 400 or p.status == 304]
        found = [p.url for p in ok]
        start = [u for u in found if u.rstrip("/") == url.rstrip("/")]
        # The crawl returns pages in completion order, which changes from run
        # to run; pick them in a fixed order, and on a rerun audit the last
        # audit's pages first, so "fixed" and "new" compare the same pages.
        rest = sorted(
            (u for u in found if u not in start[:1]),
            key=lambda u: (tag_timeline.order_page_kind(u) is None, urlsplit(u).path.count("/"), u),
        )
        pinned = [
            u
            for u in ((previous or {}).get("stages", {}).get("urls", {}).get("audited_pages") or [])
            if u in rest
        ]
        rest = pinned + [u for u in rest if u not in pinned]
        audit_urls = (start[:1] + rest)[:max_pages]
        broken_links = [{"url": p.url, "status": p.status} for p in pages if p.status >= 400]
        crawled_urls = found
        stages["urls"] = {
            "status": "ran",
            "source": "MudFish crawl",
            "pages_found": len(pages),
            "pages": len(audit_urls),
            "revalidated": sum(1 for p in pages if getattr(p, "revalidated", False)),
            "audited_pages": list(audit_urls),
        }
        if sitemap:
            from pytagmanager.discovery import url_inventory

            try:
                listed, _read = url_inventory.sitemap_urls(url)
            except Exception:
                listed = []
            summary, inv = url_inventory.inventory(
                url,
                found,
                url_inventory.links_from_pages(pages),
                listed or None,
                crawl_capped=len(pages) >= max(max_pages * 3, max_pages),
            )
            stages["urls"].update(summary)
            findings.extend(inv)
        if snapshot_store is not None:
            try:
                from pytagmanager.version_control.page_states import load_page_states

                states = load_page_states(snapshot_store)
            except ValueError:
                states = None  # first audit in this store
            if states is not None:
                page_states = {u: s for u, s in states.by_url.items()}
                stages["urls"]["changes"] = dict(states.summary)
                stages["urls"]["previous_audit_complete"] = states.both_complete
                for page_url, change in page_states.items():
                    if change in _PAGE_STATE_FINDINGS:
                        severity, message = _PAGE_STATE_FINDINGS[change]
                        findings.append(
                            _finding(
                                "urls",
                                f"page.{change}",
                                severity,
                                message,
                                url=page_url,
                                fix="Check whether the page's tracking moved with it.",
                            )
                        )

    for extra in order_urls:
        if extra not in audit_urls:
            audit_urls.append(extra)

    # 3. Browser tagging (captured once per viewport; the first viewport's
    # captures feed the other stages) ---------------------------------------
    viewports = list(viewports) or ["desktop"]
    probing = probe_interactions or click or len(viewports) > 1
    reload_urls = [u for u in audit_urls if tag_timeline.order_page_kind(u) == "confirmation"]
    by_viewport: dict[str, list[tag_timeline.PageCapture]] = {}
    for vp in viewports:
        by_viewport[vp] = (
            tag_timeline.capture_pages(
                audit_urls,
                wait_ms=wait_ms,
                viewport=vp,
                probe=probing,
                click=click,
                reload_urls=reload_urls if vp == viewports[0] else (),
            )
            if audit_urls
            else []
        )
    captures = by_viewport[viewports[0]]
    runtime_tags: dict[str, dict[str, Any]] = {}
    paths: set[str] = set()
    hits = 0
    for capture in captures:
        if capture.error:
            findings.append(
                _finding(
                    "browser",
                    "page.render_failed",
                    "medium",
                    f"The page could not be rendered: {capture.error}",
                    url=capture.url,
                )
            )
            continue
        entries = list(capture.entries)
        summary = tag_timeline.summarize(entries)
        hits += summary["hits"]
        paths.update(summary["paths"])
        kind = tag_timeline.order_page_kind(capture.final_url, capture.title)
        order_checks = tag_timeline.check_order_page(
            entries, kind=kind, reload_entries=capture.reload_entries
        )
        for f in (
            tag_timeline.check_order(entries)
            + tag_timeline.check_duplicates(entries)
            + order_checks
            + tag_timeline.check_ga4_limits(entries)
            + tag_timeline.check_data_quality(entries, observed_ms=wait_ms + 2000)
        ):
            tag_id = f.message.split(" ", 1)[0] if f.message.startswith(("ga4:", "meta:")) else None
            findings.append(
                _finding(
                    "browser",
                    f.rule,
                    f.severity,
                    f.message,
                    url=capture.url,
                    tag_id=tag_id,
                    evidence=f.evidence,
                )
            )
        for tag in tag_timeline.client_tags_from_timeline(entries)["tags"]:
            merged = runtime_tags.setdefault(tag["tag_id"], {**tag, "events": [], "pages": 0})
            merged["pages"] += 1
            merged["sends_event_id"] = merged["sends_event_id"] or tag["sends_event_id"]
            for e in tag["events"]:
                if e not in merged["events"]:
                    merged["events"].append(e)
    if probing:
        from pytagmanager.runtime import interaction_probe

        for page_url in audit_urls:
            per = {
                vp: next((c for c in caps if c.url == page_url and not c.error), None)
                for vp, caps in by_viewport.items()
            }
            per = {vp: c for vp, c in per.items() if c is not None}
            if not per:
                continue
            findings.extend(
                interaction_probe.compare_viewports(
                    page_url,
                    {vp: c.probe or {} for vp, c in per.items()},
                    {
                        vp: sorted(
                            {e.data["tag_id"] for e in c.entries if e.kind in ("ga4", "meta")}
                        )
                        for vp, c in per.items()
                    }
                    if len(per) > 1
                    else {},
                    {vp: c.clicks for vp, c in per.items() if c.clicks} or None,
                )
            )
    # Data not collected ------------------------------------------------------
    rendered_ok = [c for c in captures if not c.error]
    for g in tag_timeline.check_collection_gaps(
        [
            {
                "url": c.url,
                "type": tag_timeline.page_type(c.final_url, c.title, c.html),
                "entries": list(c.entries),
                "failed_hits": c.failed_hits,
                "requests": c.requests,
            }
            for c in rendered_ok
        ]
    ):
        findings.append(
            _finding(
                "browser",
                g["rule"],
                g["severity"],
                g["message"],
                url=g["url"],
                tag_id=g["evidence"].get("tag"),
                fix=g["fix"],
                evidence=g["evidence"],
            )
        )

    from pytagmanager.runtime import interaction_probe, red_flags

    coverage_rows: dict[str, list[dict[str, Any]]] = {}
    runtime_methods: dict[str, int] = {}
    for c in rendered_ok:
        for m, n in tag_timeline.tagging_methods(list(c.entries)).items():
            runtime_methods[m] = runtime_methods.get(m, 0) + n
    container_methods = None
    if web_container is not None:
        from pytagmanager.gtm import trigger_methods

        try:
            container_methods = trigger_methods.classify(web_container)
        except Exception as exc:  # unreadable export
            findings.append(
                _finding(
                    "browser",
                    "gtm.unreadable",
                    "low",
                    f"The web container could not be read: {exc}",
                )
            )
        else:
            for f in container_methods["findings"]:
                findings.append(
                    _finding(
                        "browser",
                        f["rule"],
                        f["severity"],
                        f["message"],
                        fix=f["fix"],
                        evidence=f["evidence"],
                    )
                )
    red_flag_count = 0
    for c in rendered_ok:
        for f in red_flags.check(list(c.entries), c.requests, c.failed_hits):
            red_flag_count += 1
            findings.append(
                _finding(
                    "browser",
                    f["rule"],
                    f["severity"],
                    f["message"],
                    url=c.url,
                    tag_id=f["tag_id"],
                    fix=f["fix"],
                    evidence=f["evidence"],
                )
            )
        if c.probe:
            rows = interaction_probe.coverage(c.probe, c.clicks)
            coverage_rows[c.url] = rows
            findings.extend(interaction_probe.coverage_findings(c.url, rows, c.scroll, c.hover))

    for page_url, n, median in tag_timeline.hit_volume_outliers(
        {c.url: sum(1 for e in c.entries if e.kind in ("ga4", "meta")) for c in rendered_ok}
    ):
        findings.append(
            _finding(
                "browser",
                "data.hit_volume_outlier",
                "medium",
                f"The page sent {n} tag hits; the audited pages' median is {median}. Something fires in a loop "
                "or on every scroll/mutation.",
                url=page_url,
                fix="Find the repeating tag in the page's timeline and limit its trigger (once per page).",
                evidence={"hits": n, "median": median},
            )
        )

    # Inventory: tags and events per page, vendors, cookies --------------------
    page_tags = {
        c.url: {
            t: sorted(
                {
                    e.data["event"]
                    for e in c.entries
                    if e.kind in ("ga4", "meta") and e.data["tag_id"] == t
                }
            )
            for t in sorted({e.data["tag_id"] for e in c.entries if e.kind in ("ga4", "meta")})
        }
        for c in rendered_ok
    }
    vendor_pages: dict[str, list[str]] = {}
    cookies: set[str] = set()
    for c in rendered_ok:
        for v in tag_timeline.vendors(c.requests, c.final_url):
            vendor_pages.setdefault(v, []).append(c.url)
        cookies.update(e.data.get("key", "") for e in c.entries if e.kind == "cookie")
        cookies.update(sc.split("=", 1)[0].strip() for sc in c.set_cookies)
    if approved_vendors is not None:
        allowed = [d.lower().lstrip(".") for d in approved_vendors]
        for host, on in sorted(vendor_pages.items()):
            if not any(host == d or host.endswith("." + d) for d in allowed):
                findings.append(
                    _finding(
                        "browser",
                        "governance.unapproved_vendor",
                        "medium",
                        f"The site sends requests to {host}, which is not on the approved vendor list.",
                        url=on[0],
                        fix="Approve the vendor, or find which tag or script loads it and remove it.",
                        evidence={"host": host, "pages": on[:10]},
                    )
                )

    # Consent: the same pages with Global Privacy Control on --------------------
    gpc_captures = (
        {
            c.url: c
            for c in tag_timeline.capture_pages(
                audit_urls, wait_ms=wait_ms, viewport=viewports[0], gpc=True
            )
        }
        if consent and audit_urls
        else {}
    )
    for c in rendered_ok:
        g = gpc_captures.get(c.url)
        for f in tag_timeline.check_consent(
            list(c.entries),
            list(g.entries) if g and not g.error else None,
            g.requests if g and not g.error else (),
        ):
            findings.append(
                _finding("browser", f.rule, f.severity, f.message, url=c.url, evidence=f.evidence)
            )

    # Conversion flow in one session ------------------------------------------
    if funnel is False or not audit_urls:
        stages["funnel"] = {
            "status": "skipped",
            "reason": "turned off" if funnel is False else "no pages",
        }
    else:
        from pytagmanager.runtime import funnel as funnel_mod

        confirmation = next(
            (u for u in order_urls if tag_timeline.order_page_kind(u) == "confirmation"), None
        )
        steps = (
            list(funnel)
            if not isinstance(funnel, bool)
            else funnel_mod.discover_steps(
                audit_urls[0],
                list(dict.fromkeys(audit_urls + list(crawled_urls))),
                add_to_cart=funnel_add_to_cart,
                confirmation_url=confirmation,
                html_by_url={c.url: c.html for c in rendered_ok},
            )
        )
        try:
            journey = funnel_mod.capture_journey(steps, viewport=viewports[0], wait_ms=wait_ms)
        except Exception as exc:  # no browser
            stages["funnel"] = {"status": "skipped", "reason": f"{type(exc).__name__}: {exc}"}
        else:
            analysis = funnel_mod.analyze_journey(journey)
            findings.extend(analysis["findings"])
            reached = [r["step"] for r in analysis["steps"] if not r["error"]]
            stages["funnel"] = {
                "status": "ran",
                "steps": analysis["steps"],
                "reached": " > ".join(reached),
                "not_reached": [n for n, _ in funnel_mod.STAGES if n not in reached],
            }
            for name in stages["funnel"]["not_reached"]:
                if name == "add_to_cart" and not funnel_add_to_cart:
                    continue
                findings.append(
                    _finding(
                        "funnel",
                        "funnel.step_not_audited",
                        "info",
                        f"The flow's '{name}' step was not reached, so its tracking is unchecked.",
                        fix={
                            "confirmation": "Pass a test order's thank-you page with --order-url.",
                            "add_to_cart": "Pass --funnel-add-to-cart, or a step with the button's selector.",
                        }.get(name, f"Pass the {name} page with --funnel-step {name}=URL."),
                        evidence={"step": name},
                    )
                )

    stages["browser"] = {
        "status": "ran",
        "viewports": viewports,
        "consent_run": "Global Privacy Control" if gpc_captures else "off",
        "red_flags": red_flag_count,
        "methods_seen": runtime_methods,
        "page_types": {
            c.url: tag_timeline.page_type(c.final_url, c.title, c.html) or "other"
            for c in rendered_ok
        },
        "container_methods": container_methods["methods"] if container_methods else None,
        "coverage": coverage_rows,
        "vendors": len(vendor_pages),
        "cookies": len(cookies - {""}),
        "order_pages": sum(
            1 for c in captures if tag_timeline.order_page_kind(c.final_url, c.title)
        ),
        "pages_rendered": sum(1 for c in captures if not c.error),
        "hits": hits,
        "tags": sorted(runtime_tags),
        "paths": sorted(paths),
        "page_tags": page_tags,
        "vendor_hosts": sorted(vendor_pages),
        "technologies": summarize(m for c in rendered_ok for m in c.providers),
        "cookie_names": sorted(cookies - {""}),
    }

    # 2. Content ------------------------------------------------------------
    if data_check is None:
        stages["content"] = {
            "status": "skipped",
            "reason": "not configured (data_check / --data-check-model)",
        }
    else:
        try:
            from pytagmanager.datacheck import _quillsift, check_page_data

            _quillsift()
        except RuntimeError as exc:
            stages["content"] = {"status": "skipped", "reason": str(exc)}
        else:
            checked = matched = 0
            for capture in captures:
                if capture.error or not capture.html:
                    continue
                try:
                    result = check_page_data(
                        capture.html, capture.final_url, capture.data_layer, **data_check
                    )
                except Exception as exc:
                    findings.append(
                        _finding(
                            "content",
                            "content.check_failed",
                            "low",
                            f"{type(exc).__name__}: {exc}",
                            url=capture.url,
                        )
                    )
                    continue
                for c in result.checks:
                    checked += 1
                    if c.status == "match":
                        matched += 1
                    elif c.status == "mismatch":
                        findings.append(
                            _finding(
                                "content",
                                "content.value_mismatch",
                                "high",
                                c.explanation,
                                url=capture.url,
                                fix=f"Make the dataLayer's {c.datalayer_path} carry the value the page shows.",
                                evidence={
                                    "field": c.name,
                                    "datalayer": c.datalayer_value,
                                    "page": c.page_value,
                                },
                            )
                        )
                    elif c.status == "not_tracked":
                        findings.append(
                            _finding(
                                "content",
                                "content.not_tracked",
                                "medium",
                                c.explanation,
                                url=capture.url,
                                evidence={"field": c.name, "page": c.page_value},
                            )
                        )
            stages["content"] = {
                "status": "ran",
                "source": "QuillSift",
                "fields_checked": checked,
                "fields_matched": matched,
            }

    # 4. Server-side tagging ------------------------------------------------
    sgtm_lint_count = None
    if sgtm_container is not None:
        try:
            import pytagshield

            lint = getattr(pytagshield, "sgtm_lint", None)
        except ImportError:
            lint = None
        if lint is not None:
            lint_findings = lint(dict(sgtm_container))
            sgtm_lint_count = len(lint_findings)
            for f in lint_findings:
                findings.append(
                    _finding(
                        "server",
                        f["rule"],
                        f["severity"],
                        f["message"],
                        fix=f["fix"],
                        evidence={"item": f["item"]},
                    )
                )
    if server_tags is None and sgtm_container is not None:
        try:
            import pytagshield

            server_tags = pytagshield.server_manifest(sgtm=dict(sgtm_container))
        except ImportError:
            stages["server"] = {
                "status": "skipped",
                "reason": "reading a server-side GTM container needs PyTagShield (`pip install pytagshield`), "
                "or pass its manifest: `pytagshield-server --manifest --sgtm server.json`",
            }
    if server_tags is None:
        stages.setdefault(
            "server",
            {
                "status": "skipped",
                "reason": "no server-side tags given (server_tags / sgtm_container)",
            },
        )
    else:
        client = {"schema": "pytagmanager.client_tags.v1", "tags": []}
        by_id: dict[str, dict[str, Any]] = {}
        sources = [("runtime", list(runtime_tags.values()))]
        if web_container is not None:
            sources.append(("container", client_tags_from_container(web_container)["tags"]))
        for _, tags in sources:
            for tag in tags:
                merged = by_id.setdefault(
                    tag["tag_id"], {"tag_id": tag["tag_id"], "events": [], "sends_event_id": False}
                )
                merged["sends_event_id"] = merged["sends_event_id"] or tag.get(
                    "sends_event_id", False
                )
                for e in tag.get("events") or ["*"]:
                    if e not in merged["events"]:
                        merged["events"].append(e)
        client["tags"] = list(by_id.values())
        for f in overlap_check(server_tags, client):
            findings.append(
                _finding(
                    "server",
                    f["rule"],
                    f["severity"],
                    f["message"],
                    tag_id=f["tag_id"],
                    fix=f["fix"],
                    evidence={"server_tag": f["destination"]} if f["destination"] else {},
                )
            )
        stages["server"] = {
            "status": "ran",
            "server_tags": len(server_tags.get("destinations", [])),
            "browser_tags_compared": len(client["tags"]),
        }
        if sgtm_lint_count is not None:
            stages["server"]["container_lint_findings"] = sgtm_lint_count

    # 5. Performance (Lighthouse CI) ---------------------------------------
    if lighthouse is None:
        stages["performance"] = {
            "status": "skipped",
            "reason": "not configured (lighthouse / --lighthouse-runs)",
        }
    else:
        from pytagmanager.audit.lighthouse import LighthouseUnavailable, run_lighthouse_ci

        options = dict(lighthouse)
        lh_pages = (audit_urls or [url])[: int(options.pop("pages", 1))]
        results = []
        try:
            for page_url in lh_pages:
                ci = run_lighthouse_ci(page_url, **options)
                results.append(
                    {
                        "url": page_url,
                        "status": ci.status,
                        "confidence": ci.confidence,
                        "completed_runs": ci.completed_runs,
                        "categories": {k: round(v.median, 3) for k, v in ci.categories.items()},
                        "metrics": {k: round(v.median, 1) for k, v in ci.metrics.items()},
                        "budgets": [b.to_dict() for b in ci.budget_results],
                    }
                )
                for b in ci.budget_results:
                    if not b.passed:
                        findings.append(
                            _finding(
                                "performance",
                                "lighthouse.budget_failed",
                                "medium",
                                f"Lighthouse {b.key} median {b.observed} misses the budget {b.limit}"
                                + (f" ({b.reason})" if b.reason else "")
                                + ".",
                                url=page_url,
                                fix="Check the timeline's tag paths: tags loaded directly in the page cost "
                                "main-thread time; `perf --isolate` measures one vendor's share.",
                                evidence=b.to_dict(),
                            )
                        )
                if ci.insufficient_data:
                    findings.append(
                        _finding(
                            "performance",
                            "lighthouse.insufficient_data",
                            "info",
                            f"Only {ci.completed_runs} Lighthouse run(s) completed; the numbers are not reliable.",
                            url=page_url,
                        )
                    )
            stages["performance"] = {"status": "ran", "source": "Lighthouse CI", "pages": results}
            if previous is not None:
                findings.extend(_lighthouse_regressions(previous, results))
        except LighthouseUnavailable as exc:
            stages["performance"] = {"status": "skipped", "reason": str(exc)}

    # Security (passive) and SEO ---------------------------------------------
    rendered = [c for c in captures if not c.error]
    if not security:
        stages["security"] = {"status": "skipped", "reason": "turned off"}
    else:
        from pytagmanager.runtime import security_scan

        before = len(findings)
        for c in rendered:
            findings.extend(
                security_scan.scan(
                    c.final_url,
                    c.html,
                    document_headers=c.document_headers,
                    responses=c.cors_responses,
                    set_cookies=c.set_cookies,
                    requests=c.requests,
                    hits=[e.data for e in c.entries if e.kind in ("ga4", "meta")],
                )
            )
        stages["security"] = {
            "status": "ran",
            "mode": "passive (no attack traffic)",
            "pages": len(rendered),
            "findings": len(findings) - before,
        }
    if not seo:
        stages["seo"] = {"status": "skipped", "reason": "turned off"}
    else:
        from pytagmanager.runtime import seo_scan

        parser = seo_scan.quillsift_parser()
        before = len(findings)
        findings.extend(
            seo_scan.scan(
                [{"url": c.final_url, "html": c.html} for c in rendered],
                broken_links=broken_links,
                parse_html=parser,
            )
        )
        stages["seo"] = {
            "status": "ran",
            "content_parsing": "QuillSift"
            if parser
            else "head only (install pytagmanager[quillsift] for content checks)",
            "pages": len(rendered),
            "findings": len(findings) - before,
        }

    # Rerun context -----------------------------------------------------------
    resolved: list[dict[str, Any]] = []
    if previous is not None:
        before = {finding_key(f): f for f in previous.get("findings", [])}
        fixed_before = {
            finding_key(f)
            for f in previous.get("resolved", [])
            if f.get("status", "fixed") == "fixed"
        }
        now = {finding_key(f) for f in findings}
        for f in findings:
            key = finding_key(f)
            if key in before:
                f["since_last_audit"] = "still_open"
                f["first_seen"] = before[key].get("first_seen") or previous.get("audited_at")
                f["audits_open"] = int(before[key].get("audits_open", 1)) + 1
            else:
                f["since_last_audit"] = "reopened" if key in fixed_before else "new"
                f["first_seen"] = started
                f["audits_open"] = 1
            if page_states.get(f.get("url") or "") not in (None, "unchanged"):
                f["page_change"] = page_states[f["url"]]
        # Gone from this audit: fixed only if its page was audited again and
        # its stage ran; otherwise it was not rechecked.
        rechecked_pages = {c.url for c in captures if not c.error} | {
            c.final_url for c in captures if not c.error
        }
        resolved = []
        for k, f in before.items():
            if k in now:
                continue
            f = dict(f)
            stage_ran = (stages.get(f["stage"]) or {}).get("status") == "ran"
            page_ok = (
                not f.get("url")
                or f["url"] in rechecked_pages
                or f["stage"] in ("urls", "server", "seo")
            )
            f["status"] = "fixed" if stage_ran and page_ok else "not_rechecked"
            f["fixed_at"] = started if f["status"] == "fixed" else None
            resolved.append(f)
        # What stopped being collected, or started, since the last audit.
        old_tags = ((previous.get("stages") or {}).get("browser") or {}).get("page_tags") or {}
        new_findings = []
        for page_url, tags in page_tags.items():
            before_tags = old_tags.get(page_url)
            if before_tags is None:
                continue
            for t, events in before_tags.items():
                if t not in tags:
                    new_findings.append(
                        _finding(
                            "browser",
                            "rerun.tag_stopped",
                            "high",
                            f"{t} fired on this page in the last audit and not in this one: its data stopped arriving.",
                            url=page_url,
                            tag_id=t,
                            fix="Check the tag, its trigger and the container version published since.",
                            evidence={"tag": t, "events_before": events},
                        )
                    )
                    continue
                gone = sorted(set(events) - set(tags[t]))
                if gone:
                    new_findings.append(
                        _finding(
                            "browser",
                            "rerun.events_stopped",
                            "medium",
                            f"{t} no longer receives {', '.join(gone)} on this page (it did in the last audit).",
                            url=page_url,
                            tag_id=t,
                            fix="Check the triggers and dataLayer pushes behind these events.",
                            evidence={"tag": t, "events": gone},
                        )
                    )
            for t in sorted(set(tags) - set(before_tags)):
                new_findings.append(
                    _finding(
                        "browser",
                        "rerun.tag_added",
                        "info",
                        f"{t} fires on this page now and did not in the last audit.",
                        url=page_url,
                        tag_id=t,
                        fix="Confirm the new tag was intended and approved.",
                        evidence={"tag": t},
                    )
                )
        old_vendors = set(
            ((previous.get("stages") or {}).get("browser") or {}).get("vendor_hosts") or []
        )
        if old_vendors:
            for host in sorted(set(vendor_pages) - old_vendors):
                new_findings.append(
                    _finding(
                        "browser",
                        "rerun.vendor_added",
                        "info",
                        f"The site now sends requests to {host}, which it did not in the last audit.",
                        url=vendor_pages[host][0],
                        fix="Confirm the new vendor was intended and approved.",
                        evidence={"host": host},
                    )
                )
        for f in new_findings:
            f["since_last_audit"] = "new"
        findings.extend(new_findings)

    findings.sort(
        key=lambda f: (
            _RANK.get(f["severity"], 9),
            _STAGE_PRIORITY.index(f["stage"]),
            f.get("url") or "",
            f["rule"],
        )
    )
    for f in findings:
        kind = issue_type(f["rule"])
        if kind:
            f["issue_type"] = kind
    counts: dict[str, int] = {}
    for f in findings:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    return {
        "schema": REPORT_SCHEMA,
        "url": url,
        "audited_at": started,
        "stages": {name: stages[name] for name in STAGES},
        "summary": {
            "findings": counts,
            "tagging_issues": {
                k: sum(1 for f in findings if f.get("issue_type") == k) for k in ISSUE_TYPES
            },
            "new": sum(1 for f in findings if f.get("since_last_audit") == "new"),
            "resolved": len(resolved),
            "fixed": sum(1 for f in resolved if f.get("status") == "fixed"),
            "not_rechecked": sum(1 for f in resolved if f.get("status") == "not_rechecked"),
            "still_open": sum(1 for f in findings if f.get("since_last_audit") == "still_open"),
            "reopened": sum(1 for f in findings if f.get("since_last_audit") == "reopened"),
        },
        "findings": findings,
        "resolved": resolved,
    }


_STAGE_TITLES = {
    "urls": "URLs (MudFish)",
    "content": "Content (QuillSift)",
    "browser": "Browser tagging (PyTagManager)",
    "funnel": "Conversion flow (one session)",
    "server": "Server-side tagging (PyTagShield)",
    "security": "Security (passive)",
    "performance": "Performance (Lighthouse CI)",
    "seo": "SEO (QuillSift content parse)",
}


def _overview(report: Mapping[str, Any]) -> list[str]:
    """What is possible, what is done, what is not done correctly."""
    b = report["stages"].get("browser") or {}
    flow = report["stages"].get("funnel") or {}
    server = report["stages"].get("server") or {}
    lines = ["", "## Overview", "", "**What is possible on these pages**", ""]
    types: dict[str, int] = {}
    for t in (b.get("page_types") or {}).values():
        types[t] = types.get(t, 0) + 1
    if types:
        lines.append(
            f"- {sum(types.values())} page(s) audited: "
            + ", ".join(f"{n} {t}" for t, n in sorted(types.items()))
            + ". Each page type has GA4 events it should send (product: view_item, cart: view_cart, checkout: "
            "begin_checkout, confirmation: purchase)."
        )
    totals: dict[str, int] = {}
    regions: dict[str, int] = {}
    for rows in (b.get("coverage") or {}).values():
        for row in rows:
            regions[row["region"]] = regions.get(row["region"], 0) + row["elements"]
            for k in (
                "elements",
                "clicked",
                "tracked",
                "with_id_or_data",
                "class_or_text_only",
                "div_clickables",
                "below_fold",
            ):
                totals[k] = totals.get(k, 0) + int(row.get(k) or 0)
    if totals:
        lines.append(
            f"- {totals['elements']} clickable element(s): "
            + ", ".join(f"{n} in the {r}" for r, n in regions.items())
            + f"; {totals['below_fold']} below the fold. {totals['with_id_or_data']} can be targeted by id or data "
            f"attribute, {totals['class_or_text_only']} only by class or text, {totals['div_clickables']} are "
            "clickable divs/spans."
        )
    if flow.get("status") == "ran":
        lines.append(
            "- Conversion flow: home > listing > product > add to cart > cart > checkout > confirmation; reached "
            f"in this audit: {flow.get('reached') or 'none'}."
        )
    lines += ["", "**What is done**", ""]
    tags = b.get("tags") or []
    if tags:
        lines.append(f"- {len(tags)} tag id(s) send data from the browser: {', '.join(tags[:10])}.")
    events = sorted(
        {ev for pt in (b.get("page_tags") or {}).values() for evs in pt.values() for ev in evs}
    )
    if events:
        lines.append(
            f"- Events collected: {', '.join(events[:25])}{' ...' if len(events) > 25 else ''}."
        )
    if b.get("methods_seen"):
        lines.append(
            "- Tagging methods in use (seen at runtime): "
            + ", ".join(
                f"{m} ({n})" for m, n in sorted(b["methods_seen"].items(), key=lambda kv: -kv[1])
            )
            + "."
        )
    if b.get("container_methods"):
        lines.append(
            "- In the web container: "
            + "; ".join(
                f"{m['method']}: {m['tags']} tag(s)"
                + (f" (on {', '.join(m['bindings'])})" if m["bindings"] else "")
                for m in b["container_methods"]
            )
            + "."
        )
    if totals.get("clicked"):
        lines.append(
            f"- Interactions: {totals['tracked']} of {totals['clicked']} sampled clicks were tracked."
        )
    if server.get("status") == "ran":
        lines.append(
            f"- Server-side GTM: {server.get('server_tags', 0)} server tag(s) compared with the browser."
        )
    lines += ["", "**What is not done correctly**", ""]
    counts = report["summary"].get("tagging_issues") or {}
    lines.append(
        "- " + " · ".join(f"{title}: {counts.get(k, 0)}" for k, title in ISSUE_TYPES.items())
    )
    top = [f for f in report["findings"] if f.get("issue_type") and f["severity"] == "high"]
    seen: set[str] = set()
    for f in top:
        if f["rule"] in seen:
            continue
        seen.add(f["rule"])
        lines.append(f"- **{f['rule']}**: {f['message']}")
        if len(seen) >= 6:
            break
    return lines


def _cell(text: str) -> str:
    """Text from a page, kept inside its table cell."""
    return " ".join(text.split()).replace("|", "\\|")


def render_markdown(report: Mapping[str, Any]) -> str:
    """The unified report as Markdown: stage status, then every finding
    ranked by severity, then what was resolved since the last audit."""
    lines = [f"# Site audit: {report['url']}", "", f"Audited {report['audited_at']}.", ""]
    counts = report["summary"]["findings"]
    total = sum(counts.values())
    sev = ", ".join(f"{counts[s]} {s}" for s in ("high", "medium", "low", "info") if counts.get(s))
    lines.append(f"**{total} finding(s)**" + (f": {sev}." if sev else "."))
    lines += _overview(report)
    summ = report["summary"]
    if report.get("resolved") is not None and "fixed" in summ:
        lines += [
            "",
            "## Since the last audit",
            "",
            f"**{summ['fixed']} fixed** · {summ['still_open']} still open · {summ['new']} new · "
            f"{summ['reopened']} reopened · {summ['not_rechecked']} not rechecked",
        ]
        fixed = [f for f in report["resolved"] if f.get("status") == "fixed"]
        if fixed:
            lines += [
                "",
                "**Fixed** (shown in the last audit, gone now on a page audited again):",
                "",
            ]
            by_rule: dict[str, list[Mapping[str, Any]]] = {}
            for f in fixed:
                by_rule.setdefault(f["rule"], []).append(f)
            for rule, group in sorted(by_rule.items()):
                pages = sorted({f.get("url") or "" for f in group} - {""})
                lines.append(
                    f"- `{rule}` ({len(group)}): {group[0]['message']} Pages: {', '.join(pages[:5])}"
                )
        reopened = [f for f in report["findings"] if f.get("since_last_audit") == "reopened"]
        if reopened:
            lines += ["", "**Reopened** (fixed in the last audit, back now):", ""]
            lines += [f"- `{f['rule']}` {f.get('url') or ''}: {f['message']}" for f in reopened]
        stuck = sorted(
            (f for f in report["findings"] if f.get("audits_open", 1) > 1),
            key=lambda f: (-f["audits_open"], _RANK.get(f["severity"], 9)),
        )[:10]
        if stuck:
            lines += ["", "**Open the longest:**", ""]
            lines += [
                f"- `{f['rule']}` {f.get('url') or ''}: open in {f['audits_open']} audits (since {f.get('first_seen')})"
                for f in stuck
            ]
        not_checked = [f for f in report["resolved"] if f.get("status") == "not_rechecked"]
        if not_checked:
            lines += [
                "",
                f"_{len(not_checked)} finding(s) from the last audit were not rechecked (page not audited or stage "
                "skipped this time); they are not counted as fixed._",
            ]
    lines += ["", "| Stage | Status | Details |", "| --- | --- | --- |"]
    for name in STAGES:
        stage = report["stages"][name]
        if stage["status"] == "skipped":
            details = stage["reason"]
        else:

            def fmt(v: Any) -> str:
                if isinstance(v, Mapping):
                    return ", ".join(f"{k.replace('_', ' ')} {n}" for k, n in v.items())
                return str(len(v)) if isinstance(v, list) else str(v)

            details = "; ".join(
                f"{k.replace('_', ' ')}: {fmt(v)}"
                for k, v in stage.items()
                if k
                not in (
                    "status",
                    "paths",
                    "tags",
                    "page_tags",
                    "vendor_hosts",
                    "technologies",
                    "cookie_names",
                    "steps",
                    "coverage",
                    "audited_pages",
                    "methods_seen",
                    "page_types",
                    "container_methods",
                )
                and not (name == "performance" and k == "pages")
            )
        lines.append(f"| {_STAGE_TITLES[name]} | {stage['status']} | {details} |")
    flags = [f for f in report["findings"] if f["rule"].startswith("redflag.")]
    if flags:
        lines += ["", "**Red flags:**", ""]
        seen_rules: dict[str, list[str]] = {}
        for f in flags:
            seen_rules.setdefault(f["rule"], []).append(f.get("url") or "")
        for rule, urls in seen_rules.items():
            lines.append(f"- `{rule}` on {len(urls)} page(s)")
    cov = (report["stages"]["browser"] or {}).get("coverage") or {}
    if cov:
        lines += [
            "",
            "**Tagging coverage by page region** (clickable elements; clicked = sampled, tracked = a "
            "dataLayer push or tag hit followed):",
            "",
            "| Page | Region | Elements | Above fold | Below fold | CTAs | Clicked | Tracked |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for page_url, rows in cov.items():
            for row in rows:
                lines.append(
                    f"| {page_url} | {row['region']} | {row['elements']} | {row['above_fold']} | "
                    f"{row['below_fold']} | {row['ctas']} | {row['clicked']} | {row['tracked']} |"
                )
    flow = report["stages"].get("funnel") or {}
    if flow.get("status") == "ran" and flow.get("steps"):
        lines += [
            "",
            "**Conversion flow (one visitor session):**",
            "",
            "| Step | URL | Expected | Sent | Missing |",
            "| --- | --- | --- | --- | --- |",
        ]
        for row in flow["steps"]:
            missing = ", ".join(row["missing"]) or ("step failed" if row["error"] else "-")
            lines.append(
                f"| {row['step']} | {row['url']} | {', '.join(row['expected'])} | "
                f"{', '.join(row['events']) or '-'} | {missing} |"
            )
    browser = report["stages"]["browser"]
    if browser.get("vendor_hosts") or browser.get("cookie_names"):
        lines += [
            "",
            f"**Third parties contacted ({len(browser.get('vendor_hosts') or [])}):** "
            + (", ".join(browser.get("vendor_hosts") or []) or "none"),
            "",
            f"**Cookies ({len(browser.get('cookie_names') or [])}):** "
            + (", ".join(browser.get("cookie_names") or []) or "none"),
        ]
    if browser.get("technologies"):
        lines += [
            "",
            "**Marketing technology seen on the network:**",
            "",
            "| Technology | Category | Accounts | Sent data | Confidence |",
            "| --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| {t['name']} | {t['category'].replace('_', ' ')} | {_cell(', '.join(t['accounts'])) or '-'} | "
            f"{'yes' if t['sent_data'] else 'no, requests failed' if t['requests_failed'] else 'no, code loaded only'} | {t['confidence']} |"
            for t in browser["technologies"]
        ]
    perf = report["stages"]["performance"]
    if perf["status"] == "ran" and perf.get("pages"):
        lines += [
            "",
            "**Lighthouse CI (medians; rerun every audit, previous audit in brackets):**",
            "",
            "| Page | Performance | LCP ms | TBT ms | CLS | Runs |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for p in perf["pages"]:
            m, c = p["metrics"], p["categories"]
            prev = p.get("previous") or {}
            pm, pc = prev.get("metrics", {}), prev.get("categories", {})

            def cell(now, before):
                if now is None:
                    return "-"
                return f"{now} ({before})" if before is not None and before != now else str(now)

            lines.append(
                f"| {p['url']} | {cell(c.get('performance'), pc.get('performance'))} | "
                f"{cell(m.get('lcp_ms'), pm.get('lcp_ms'))} | {cell(m.get('tbt_ms'), pm.get('tbt_ms'))} | "
                f"{cell(m.get('cls'), pm.get('cls'))} | {p['completed_runs']} |"
            )
    if report["stages"]["browser"].get("paths"):
        lines += ["", "**Tag paths seen:** " + "; ".join(report["stages"]["browser"]["paths"])]

    def grouped(items: Sequence[Mapping[str, Any]]) -> list[str]:
        """One line per rule: severity, pages, an example and the fix."""
        out: list[str] = []
        by_rule: dict[str, list[Mapping[str, Any]]] = {}
        for f in items:
            by_rule.setdefault(f["rule"], []).append(f)
        for rule, group in sorted(
            by_rule.items(), key=lambda kv: (_RANK.get(kv[1][0]["severity"], 9), kv[0])
        ):
            pages = sorted({f.get("url") or "" for f in group} - {""})
            new = sum(1 for f in group if f.get("since_last_audit") == "new")
            badge = f", {new} new" if new else ""
            out.append(
                f"- **{group[0]['severity'].upper()}** `{rule}`: {len(group)} finding(s) on {len(pages)} page(s){badge}. "
                f"{group[0]['message']}"
            )
            if group[0].get("fix"):
                out.append(f"  - Fix: {group[0]['fix']}")
        return out

    tagging = [f for f in report["findings"] if f.get("issue_type")]
    if tagging:
        lines += ["", "## Tagging issues", ""]
        lines.append(
            " · ".join(
                f"{title}: {sum(1 for f in tagging if f['issue_type'] == k)}"
                for k, title in ISSUE_TYPES.items()
            )
        )
        for kind, title in ISSUE_TYPES.items():
            items = [f for f in tagging if f["issue_type"] == kind]
            if items:
                lines += ["", f"### {title}", "", *grouped(items)]
    other = [f for f in report["findings"] if not f.get("issue_type")]
    if other:
        lines += ["", "## Other findings: security, SEO, URLs, performance", ""]
        for stage in (
            "security",
            "urls",
            "server",
            "content",
            "performance",
            "seo",
            "browser",
            "funnel",
        ):
            items = [f for f in other if f["stage"] == stage]
            if items:
                lines += ["", f"### {_STAGE_TITLES[stage]}", "", *grouped(items)]
    if report["findings"]:
        lines += ["", "## All findings, page by page", ""]
        for f in report["findings"]:
            where = " · ".join(x for x in (f.get("url"), f.get("tag_id")) if x)
            badge = (
                f" _({f['since_last_audit'].replace('_', ' ')})_"
                if f.get("since_last_audit")
                else ""
            )
            lines.append(
                f"- **{f['severity'].upper()}** `{f['rule']}` [{f['stage']}]{badge}: {f['message']}"
            )
            if where:
                lines.append(f"  - Where: {where}")
            if f.get("page_change"):
                lines.append(f"  - Page changed since the last audit: {f['page_change']}")
            if f.get("fix"):
                lines.append(f"  - Fix: {f['fix']}")
    # Lead with the issues: move the grouped sections above the stage table.
    if (
        "## Tagging issues" in lines
        or "## Other findings: security, SEO, URLs, performance" in lines
    ):
        head_end = lines.index("| Stage | Status | Details |") - 1
        start = next(
            i
            for i, x in enumerate(lines)
            if x.startswith(("## Tagging issues", "## Other findings"))
        )
        end = (
            lines.index("## All findings, page by page") - 1
            if "## All findings, page by page" in lines
            else len(lines)
        )
        block = lines[start - 1 : end]
        lines = (
            lines[:head_end]
            + block
            + ["", "## Audit details"]
            + lines[head_end : start - 1]
            + lines[end:]
        )
    if report.get("resolved"):
        lines += ["", "## Resolved since the last audit", ""]
        for f in report["resolved"]:
            state = "fixed" if f.get("status", "fixed") == "fixed" else "not rechecked"
            lines.append(f"- `{f['rule']}` {f.get('url') or f.get('tag_id') or ''} ({state})")
    return "\n".join(lines) + "\n"


def exit_code(report: Mapping[str, Any], fail_on: str | None) -> int:
    """1 when a finding at or above `fail_on` (`high`, `medium`, `low`) is
    open."""
    if not fail_on:
        return 0
    limit = _RANK[fail_on]
    return int(any(_RANK.get(f["severity"], 9) <= limit for f in report["findings"]))
