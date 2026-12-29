"""Interaction observability across viewports.

A page-load audit only sees tags that fire on load. Tags on clicks (add to
cart, sign up, checkout) need the element to be there, visible, clickable and
observable by GTM, and that differs by viewport: a desktop CTA may sit behind
a mobile menu, a cookie banner may cover it on a phone, a different element may
replace it at a breakpoint.

`probe_page()` lists the page's interactive elements (CTA-like text or a
tracking attribute), piercing open shadow roots, and reports for each: whether
it is visible, whether something else covers its centre (clicks land on the
overlay), whether it lives in shadow DOM (GTM click triggers see the host,
not the element), and whether it has a stable selector a trigger can rely on.
It also counts cross-origin iframes, whose content the page's GTM cannot see.

`compare_viewports()` turns per-viewport probes and timelines into findings.

Clicking is opt-in (`click=True`): it clicks only buttons outside forms and
in-page links, and records whether a dataLayer push or tag hit followed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

VIEWPORTS: Mapping[str, Mapping[str, Any]] = {
    "desktop": {"viewport": {"width": 1366, "height": 768}},
    "tablet": {"viewport": {"width": 768, "height": 1024}, "is_mobile": True, "has_touch": True},
    "mobile": {
        "viewport": {"width": 390, "height": 844},
        "is_mobile": True,
        "has_touch": True,
        "device_scale_factor": 3,
        "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
    },
}

PROBE_JS = r"""
(maxElements) => {
  const CTA = /(add to (cart|bag|basket)|buy|checkout|check out|sign ?up|subscribe|register|book|get started|start (free )?trial|contact|download|search|log ?in|sign ?in|apply|donate|request)/i;
  const TRACK = /^data-(gtm|track|analytics|event|ga|ptm)/i;
  const STABLE = ['data-testid', 'data-test', 'data-qa', 'data-cy', 'data-gtm', 'data-track', 'name'];
  const RISKY = /(log ?out|sign ?out|delete|remove|unsubscribe|cancel)/i;
  const FILE = /\.(pdf|zip|docx?|xlsx?|pptx?|csv|dmg|exe|mp4|mp3)(\?|$)/i;
  const fold = window.innerHeight;
  const here = location.hostname.split('.').slice(-2).join('.');
  const out = []; let index = 0;
  const regionOf = (el) => {
    const host = (n) => n && n.closest ? n : null;
    let n = el;
    while (n) {
      if (host(n) && n.closest('header,[role=banner]')) return 'header';
      if (host(n) && n.closest('nav,[role=navigation],[role=menu],[role=menubar]')) return 'menu';
      if (host(n) && n.closest('footer,[role=contentinfo]')) return 'footer';
      if (host(n) && n.closest('aside,[role=complementary]')) return 'sidebar';
      const root = n.getRootNode && n.getRootNode();
      n = root && root.host ? root.host : null;
      if (n === el) break;
    }
    return 'main';
  };
  const visit = (root, inShadow) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) visit(el.shadowRoot, true);
      if (out.length >= maxElements) return;
      const tag = el.tagName.toLowerCase();
      const clickable = tag === 'button' || (tag === 'a' && el.hasAttribute('href')) || el.getAttribute('role') === 'button' ||
        (tag === 'input' && /^(submit|button)$/i.test(el.type || '')) || el.hasAttribute('onclick') || tag === 'summary';
      const tracking = Array.from(el.attributes).some(a => TRACK.test(a.name));
      if (!clickable && !tracking) continue;
      const text = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '').replace(/\s+/g, ' ').trim().slice(0, 60);
      const style = getComputedStyle(el); const rect0 = el.getBoundingClientRect();
      const visible = rect0.width > 0 && rect0.height > 0 && style.visibility !== 'hidden' && style.display !== 'none' && Number(style.opacity) > 0.05;
      const docTop = rect0.top + window.scrollY;
      let covered = false, coveredBy = null;
      const cta = CTA.test(text) || tracking;
      if (visible && cta) {
        el.scrollIntoView({block: 'center', inline: 'center'});
        const r = el.getBoundingClientRect();
        const hitRoot = el.getRootNode();
        const pick = (x, y) => (hitRoot.elementFromPoint ? hitRoot : document).elementFromPoint(x, y);
        const own = (n) => n && (n === el || el.contains(n) || (inShadow && n.contains && n.contains(el)));
        // Covered only when the centre and both inner quarter points are.
        const pts = [[0.5, 0.5], [0.25, 0.5], [0.75, 0.5]].map(([fx, fy]) => pick(r.left + r.width * fx, r.top + r.height * fy));
        const at = pts.every((n) => n && !own(n)) ? pts[0] : null;
        if (at) {
          covered = true;
          coveredBy = at.id ? '#' + at.id : at.tagName.toLowerCase() + (at.className && typeof at.className === 'string' ? '.' + at.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
        }
      }
      let stable = el.id ? '#' + el.id : null;
      if (!stable) for (const a of STABLE) { const v = el.getAttribute(a); if (v) { stable = `[${a}="${v}"]`; break; } }
      const form = el.closest && el.closest('form');
      const href = tag === 'a' ? (el.getAttribute('href') || '') : '';
      let link = null;
      if (tag === 'a') {
        let u = null; try { u = new URL(href, location.href); } catch (e) {}
        if (!u || href.startsWith('#') || href.startsWith('javascript')) link = 'in_page';
        else if (/^(mailto|tel):/.test(u.protocol)) link = 'contact';
        else if (FILE.test(u.pathname)) link = 'download';
        else if (!u.hostname.endsWith(here)) link = 'outbound';
        else link = 'internal';
      }
      el.setAttribute('data-ptm-probe', String(index));
      out.push({
        probe: index++, tag, text, visible, covered, covered_by: coveredBy, in_shadow_dom: inShadow,
        stable_selector: stable, tracking_attribute: tracking, cta, region: regionOf(el),
        above_fold: visible && docTop < fold, link,
        safe_to_click: !form && !RISKY.test(text) && (tag !== 'a' ? !/^submit$/i.test(el.type || '') : link !== 'download'),
      });
    }
  };
  visit(document, false);
  window.scrollTo(0, 0);
  let crossOrigin = 0;
  for (const f of document.querySelectorAll('iframe')) { try { if (f.contentDocument === null) crossOrigin++; else void f.contentDocument.body; } catch (e) { crossOrigin++; } }
  return {elements: out, cross_origin_iframes: crossOrigin, fold_px: fold};
}
"""


def element_key(e: Mapping[str, Any]) -> str:
    """Identity of an element across viewports."""
    return e.get("stable_selector") or f"{e['tag']}:{e['text'].lower()}"


def probe_page(page: Any, *, max_elements: int = 40) -> dict[str, Any]:
    """Runs the probe in a loaded Playwright page."""
    return page.evaluate(PROBE_JS, max_elements)


def click_probe(
    page: Any,
    probe: Mapping[str, Any],
    *,
    hit_count: Any = lambda: 0,
    wait_ms: int = 1500,
    per_region: int = 3,
) -> dict[str, Any]:
    """Clicks a sample of visible, safe elements in each region (CTAs
    first) and records what the timeline gained (dataLayer pushes, tag
    hits). Links are followed and navigation undone; downloads, form
    submits and logout/delete-like elements are never clicked."""
    results = {}
    start_url = page.url
    taken: dict[str, int] = {}
    ordered = sorted(probe.get("elements", []), key=lambda e: (not e.get("cta"), e["probe"]))
    for e in ordered:
        if not (e["visible"] and e["safe_to_click"] and not e["covered"]):
            continue
        region = e.get("region", "main")
        if taken.get(region, 0) >= per_region:
            continue
        taken[region] = taken.get(region, 0) + 1
        before = page.evaluate("(window.__ptmTimeline || []).length")
        hits_before = hit_count()
        try:
            page.click(f'[data-ptm-probe="{e["probe"]}"]', timeout=2000)
            page.wait_for_timeout(wait_ms)
        except Exception as exc:  # not clickable at this viewport
            results[element_key(e)] = {
                "clicked": False,
                "error": type(exc).__name__,
                "region": region,
            }
            continue
        navigated = page.url != start_url
        after = (
            [] if navigated else page.evaluate(f"(window.__ptmTimeline || []).slice({int(before)})")
        )
        pushes = [x for x in after if x.get("kind") == "datalayer"]
        results[element_key(e)] = {
            "clicked": True,
            "region": region,
            "link": e.get("link"),
            "datalayer_pushes": len(pushes),
            "events": [
                p["value"].get("event")
                for p in pushes
                if isinstance(p.get("value"), dict) and p["value"].get("event")
            ],
            "hits": hit_count() - hits_before,
        }
        if navigated:
            try:
                page.go_back(wait_until="load")
                page.wait_for_timeout(500)
                if page.url != start_url:
                    page.goto(start_url, wait_until="load")
                page.evaluate(PROBE_JS, 200)  # re-mark elements on the restored page
            except Exception:
                break
    return results


def hover_probe(page: Any, probe: Mapping[str, Any], *, limit: int = 4) -> dict[str, Any]:
    """Hovers visible menu and header elements and counts clickable elements
    that only become visible on hover (mega menus)."""
    revealed = 0
    hovered = 0
    for e in probe.get("elements", []):
        if hovered >= limit or e.get("region") not in ("menu", "header") or not e["visible"]:
            continue
        hovered += 1
        try:
            page.hover(f'[data-ptm-probe="{e["probe"]}"]', timeout=1500)
            page.wait_for_timeout(400)
            revealed = max(
                revealed,
                page.evaluate(
                    """() => Array.from(document.querySelectorAll('[data-ptm-probe]')).filter(el => {
                    const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                }).length"""
                )
                - sum(1 for x in probe.get("elements", []) if x["visible"]),
            )
        except Exception:
            continue
    return {"hovered": hovered, "revealed": max(revealed, 0)}


def scroll_probe(page: Any, *, hit_count: Any = lambda: 0, wait_ms: int = 1500) -> dict[str, Any]:
    """Scrolls to the bottom in steps and records scroll tracking."""
    before = page.evaluate("(window.__ptmTimeline || []).length")
    hits_before = hit_count()
    height = page.evaluate("document.documentElement.scrollHeight")
    for frac in (0.25, 0.5, 0.75, 1.0):
        page.evaluate(f"window.scrollTo(0, {int(height * frac)})")
        page.wait_for_timeout(300)
    page.wait_for_timeout(wait_ms)
    after = page.evaluate(f"(window.__ptmTimeline || []).slice({int(before)})")
    events = [
        x["value"].get("event")
        for x in after
        if x.get("kind") == "datalayer"
        and isinstance(x.get("value"), dict)
        and x["value"].get("event")
    ]
    page.evaluate("window.scrollTo(0, 0)")
    return {"page_height": height, "datalayer_events": events, "hits": hit_count() - hits_before}


REGIONS = ("header", "menu", "main", "sidebar", "footer")


def coverage(
    probe: Mapping[str, Any] | None, clicks: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    """Per region: elements, above / below the fold, CTAs, with a tracking
    attribute, clicked, tracked when clicked."""
    rows = []
    elements = (probe or {}).get("elements", [])
    clicks = clicks or {}
    for region in REGIONS:
        els = [e for e in elements if e.get("region", "main") == region]
        if not els:
            continue
        clicked = [c for c in clicks.values() if c.get("region") == region and c.get("clicked")]
        rows.append(
            {
                "region": region,
                "elements": len(els),
                "visible": sum(1 for e in els if e["visible"]),
                "above_fold": sum(1 for e in els if e.get("above_fold")),
                "below_fold": sum(1 for e in els if e["visible"] and not e.get("above_fold")),
                "ctas": sum(1 for e in els if e.get("cta")),
                "tracking_attribute": sum(1 for e in els if e.get("tracking_attribute")),
                "with_id_or_data": sum(1 for e in els if e.get("stable_selector")),
                "class_or_text_only": sum(1 for e in els if not e.get("stable_selector")),
                "div_clickables": sum(1 for e in els if e["tag"] in ("div", "span", "li", "img")),
                "buttons": sum(1 for e in els if e["tag"] in ("button", "input", "summary")),
                "clicked": len(clicked),
                "tracked": sum(1 for c in clicked if c["datalayer_pushes"] or c["hits"]),
                "links": {
                    k: sum(1 for e in els if e.get("link") == k)
                    for k in ("internal", "outbound", "download", "contact")
                    if any(e.get("link") == k for e in els)
                },
            }
        )
    return rows


def coverage_findings(
    url: str,
    rows: Sequence[Mapping[str, Any]],
    scroll: Mapping[str, Any] | None,
    hover: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    def add(rule, severity, message, fix, evidence):
        findings.append(
            {
                "stage": "browser",
                "rule": rule,
                "severity": severity,
                "url": url,
                "tag_id": None,
                "message": message,
                "fix": fix,
                "evidence": evidence,
            }
        )

    for row in rows:
        if row["clicked"] and not row["tracked"]:
            add(
                "coverage.region_untracked",
                "medium" if row["region"] in ("main", "header", "menu") else "low",
                f"None of the {row['clicked']} element(s) clicked in the {row['region']} sent a dataLayer push or tag "
                f"hit ({row['elements']} clickable there, {row['below_fold']} below the fold).",
                f"Decide which {row['region']} interactions matter (navigation, CTAs, outbound and contact links) "
                "and track them with a click trigger on a shared data attribute.",
                {"region": row["region"], "clicked": row["clicked"], "elements": row["elements"]},
            )
    if (
        scroll is not None
        and scroll.get("page_height", 0) > 2000
        and not scroll["datalayer_events"]
        and not scroll["hits"]
    ):
        add(
            "coverage.scroll_not_tracked",
            "low",
            f"Scrolling this {scroll['page_height']} px page to the bottom sent nothing: how far visitors read "
            "below the fold is not collected.",
            "Turn on GA4 enhanced measurement scrolls, or a GTM scroll depth trigger (25/50/75/90%).",
            {"page_height": scroll["page_height"]},
        )
    if hover and hover.get("revealed"):
        add(
            "coverage.hover_only_elements",
            "info",
            f"{hover['revealed']} clickable element(s) appear only on hover (menus); touch devices never hover, "
            "and element-visibility triggers miss them.",
            "Check the menu is tracked on tap as well as on click, and test it at the mobile viewport.",
            {"revealed": hover["revealed"]},
        )
    return findings


def compare_viewports(
    url: str,
    probes: Mapping[str, Mapping[str, Any]],
    tags_by_viewport: Mapping[str, Sequence[str]],
    clicks: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Findings (as `site_audit` findings, stage `browser`) from probes and
    tag lists keyed by viewport name."""
    findings: list[dict[str, Any]] = []

    def add(rule, severity, message, fix, evidence):
        findings.append(
            {
                "stage": "browser",
                "rule": rule,
                "severity": severity,
                "url": url,
                "tag_id": None,
                "message": message,
                "fix": fix,
                "evidence": evidence,
            }
        )

    # Tags that fire at one viewport and not another.
    all_tags = sorted({t for tags in tags_by_viewport.values() for t in tags})
    for tag in all_tags:
        missing = [v for v, tags in tags_by_viewport.items() if tag not in tags]
        if missing and len(missing) < len(tags_by_viewport):
            add(
                "viewport.tag_missing",
                "medium",
                f"{tag} fired at {', '.join(v for v in tags_by_viewport if v not in missing)} but not at "
                f"{', '.join(missing)} in this audit.",
                "Re-run to rule out timing; if it repeats, check the tag's trigger: it may depend on an "
                "element, class or script that only exists at some screen sizes.",
                {"tag": tag, "missing_at": missing},
            )

    by_key: dict[str, dict[str, Mapping[str, Any]]] = {}
    for viewport, probe in probes.items():
        for e in probe.get("elements", []):
            by_key.setdefault(element_key(e), {})[viewport] = e
        if probe.get("cross_origin_iframes"):
            add(
                "interaction.cross_origin_iframe",
                "info",
                f"{probe['cross_origin_iframes']} cross-origin iframe(s) at {viewport}: the page's GTM cannot see interactions inside them.",
                "Track inside the iframe (its own container) and pass results out with postMessage.",
                {"viewport": viewport, "count": probe["cross_origin_iframes"]},
            )
            break

    for key, seen in by_key.items():
        sample = next(iter(seen.values()))
        if not (sample.get("cta", True) or sample.get("tracking_attribute")):
            continue  # ordinary links: counted in the coverage table, not reported one by one
        label = f"'{sample['text'] or key}'"
        visible_at = [v for v, e in seen.items() if e["visible"]]
        hidden_at = [v for v in probes if v not in visible_at]
        if visible_at and hidden_at:
            add(
                "interaction.hidden_at_viewport",
                "medium",
                f"{label} is visible at {', '.join(visible_at)} but not at {', '.join(hidden_at)}; a click trigger on it "
                "never fires for those visitors.",
                "Make sure the element that replaces it at that size carries the same trigger (shared data attribute).",
                {"element": key, "visible_at": visible_at, "hidden_at": hidden_at},
            )
        for viewport, e in seen.items():
            if e["visible"] and e["covered"]:
                add(
                    "interaction.covered",
                    "medium",
                    f"{label} is covered by {e['covered_by']} at {viewport}: clicks land on the overlay, not the element.",
                    "Check the overlay (cookie banner, sticky header, chat widget) at this size.",
                    {"element": key, "viewport": viewport, "covered_by": e["covered_by"]},
                )
        if sample["in_shadow_dom"]:
            add(
                "interaction.in_shadow_dom",
                "medium",
                f"{label} is inside shadow DOM: GTM click triggers see the host element, not this one.",
                "Push a dataLayer event from the component, or match on the host element.",
                {"element": key},
            )
        if not sample["stable_selector"] and (sample["tracking_attribute"] or visible_at):
            add(
                "interaction.unstable_selector",
                "low",
                f"{label} has no id or data attribute; triggers on its classes or text break across viewports, "
                "redesigns and languages.",
                "Add a data attribute (e.g. data-gtm) and trigger on it.",
                {"element": key},
            )

    if clicks:
        keys = {k for c in clicks.values() for k in c}
        for key in keys:
            results = {v: c[key] for v, c in clicks.items() if key in c and c[key].get("clicked")}
            tracked = [v for v, r in results.items() if r["datalayer_pushes"] or r["hits"]]
            untracked = [v for v in results if v not in tracked]
            if results and not tracked:
                add(
                    "interaction.not_tracked",
                    "medium",
                    f"Clicking '{key}' sent no dataLayer push and no tag hit at {', '.join(results)}: the "
                    "interaction is not collected.",
                    "If this action matters (CTA, form start, outbound link), push an event on it and add a trigger.",
                    {"element": key, "viewports": list(results)},
                )
            if tracked and untracked:
                add(
                    "interaction.tracked_at_some_viewports",
                    "high",
                    f"Clicking '{key}' is tracked at {', '.join(tracked)} but not at {', '.join(untracked)}.",
                    "The trigger depends on something that differs by screen size; trigger on a shared data attribute.",
                    {"element": key, "results": results},
                )
    return findings
