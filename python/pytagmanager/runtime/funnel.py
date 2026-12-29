"""The conversion flow, homepage to thank-you page, in one visitor session.

A page-by-page audit renders every page in a fresh browser, so it cannot see
what breaks *between* pages: the client id or session changing on the way to
checkout (a checkout subdomain without the cross-domain linker), the payment
provider showing up as the referrer of the thank-you page (a new session that
takes the credit for the sale), item ids or currency changing from product to
purchase, or a step of the funnel that sends nothing.

`capture_journey()` walks the steps in one browser context (cookies and
storage carry over, as for a real visitor) and records each step's hits and
dataLayer pushes. `analyze_journey()` turns them into findings and a funnel
table for the report.

Steps are `{"name": ..., "goto": url}` or `{"name": ..., "click": selector}`.
`discover_steps()` builds them from crawled URLs: homepage, a listing page, a
product page, an add-to-cart click (opt-in: it changes the site's cart for
this session), cart and checkout, and a thank-you page when one is given.
Nothing here fills in or submits checkout or payment forms; a thank-you page
is reached only through a URL the caller supplies (a test order).
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from pytagmanager.runtime import tag_timeline as tt
from pytagmanager.runtime.tag_timeline import TimelineEntry

# Funnel stages in order, with the GA4 events each should send.
STAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("home", ("page_view",)),
    ("listing", ("view_item_list",)),
    ("product", ("view_item",)),
    ("add_to_cart", ("add_to_cart",)),
    ("cart", ("view_cart",)),
    ("checkout", ("begin_checkout",)),
    ("confirmation", ("purchase",)),
)
_EXPECTED = dict(STAGES)

PAYMENT_REFERRERS = re.compile(
    r"(paypal\.|stripe\.com|checkout\.stripe|adyen\.|klarna\.|afterpay\.|clearpay\.|affirm\.com|"
    r"pay\.google\.com|amazonpay|mollie\.|worldpay|braintree|sagepay|opayo|3dsecure|secure5?\.|"
    r"authorize\.net|shopify\.com/checkouts|razorpay|payu\.)",
    re.IGNORECASE,
)

_ADD_TO_CART_SELECTORS = (
    "button:has-text('Add to cart')",
    "button:has-text('Add to bag')",
    "button:has-text('Add to basket')",
    "[data-testid*='add-to-cart' i]",
    "[name='add-to-cart']",
    "[data-gtm*='add_to_cart' i]",
)


@dataclass
class JourneyStep:
    name: str
    url: str
    title: str = ""
    entries: list[TimelineEntry] = field(default_factory=list)
    error: str | None = None
    hosts: tuple[str, ...] = ()
    # Analytics or advertising vendors other than Google that got data
    other_vendors: tuple[str, ...] = ()


def _listing(url: str) -> bool:
    return bool(
        re.search(
            r"/(collections?|category|categories|c|shop|catalog|products?)(/|$)",
            urlsplit(url).path,
            re.I,
        )
    )


def discover_steps(
    home: str,
    urls: Sequence[str],
    *,
    add_to_cart: bool = False,
    confirmation_url: str | None = None,
    html_by_url: Mapping[str, str] | None = None,
) -> list[dict[str, str]]:
    """The funnel's steps from what the crawl found."""
    html_by_url = html_by_url or {}
    steps = [{"name": "home", "goto": home}]
    types = {u: tt.page_type(u, "", html_by_url.get(u, "")) for u in urls}
    product = next((u for u, t in types.items() if t == "product"), None)
    listing = next(
        (u for u in urls if u not in (home, product) and types[u] is None and _listing(u)), None
    )
    if listing:
        steps.append({"name": "listing", "goto": listing})
    if product:
        steps.append({"name": "product", "goto": product})
        if add_to_cart:
            steps.append({"name": "add_to_cart", "click": " , ".join(_ADD_TO_CART_SELECTORS)})
    for name in ("cart", "checkout"):
        u = next((u for u, t in types.items() if t == name), None)
        if u:
            steps.append({"name": name, "goto": u})
    if confirmation_url:
        steps.append({"name": "confirmation", "goto": confirmation_url})
    return steps


def capture_journey(
    steps: Sequence[Mapping[str, str]],
    *,
    viewport: str = "desktop",
    wait_ms: int = 3000,
    headless: bool = True,
) -> list[JourneyStep]:
    """Runs the steps in one browser session and returns each step's
    timeline slice. A failed step is recorded and the journey continues."""
    from playwright.sync_api import sync_playwright

    from pytagmanager.observability.analytics_requests import other_tracking_vendor
    from pytagmanager.runtime import interaction_probe

    out: list[JourneyStep] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless)
        try:
            context = browser.new_context(**dict(interaction_probe.VIEWPORTS[viewport]))
            context.add_init_script(tt._INIT_SCRIPT)
            page = context.new_page()
            network: list[TimelineEntry] = []
            hosts: list[str] = []
            others: list[str | None] = []

            def on_request(request) -> None:
                hosts.append(urlsplit(request.url).hostname or "")
                others.append(other_tracking_vendor(request.url))
                try:
                    body = request.post_data
                except Exception:
                    body = None
                for hit in tt.parse_hit(request.url, body):
                    network.append(TimelineEntry(int(time.time() * 1000), hit["vendor"], hit))

            def on_failed(request) -> None:
                vendor = other_tracking_vendor(request.url)
                if vendor in others:
                    others[others.index(vendor)] = None  # its data never arrived

            page.on("request", on_request)
            page.on("requestfailed", on_failed)
            in_page_seen = 0
            for step in steps:
                net_mark, host_mark = len(network), len(hosts)
                error = None
                try:
                    if "goto" in step:
                        page.goto(step["goto"], wait_until="load")
                        in_page_seen = 0  # a new document has a new timeline
                    else:
                        page.locator(step["click"]).first.click(timeout=5000)
                    page.wait_for_timeout(wait_ms)
                except Exception as exc:
                    error = f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"
                try:
                    in_page = page.evaluate("window.__ptmTimeline || []")
                except Exception:
                    in_page = []
                new_in_page = in_page[in_page_seen:]
                in_page_seen = len(in_page)
                entries = list(tt._entries(network[net_mark:], new_in_page))
                out.append(
                    JourneyStep(
                        step["name"],
                        page.url,
                        page.title() if not error else "",
                        entries,
                        error,
                        tuple(sorted(set(hosts[host_mark:]) - {""})),
                        tuple(sorted({v for v in others[host_mark:] if v})),
                    )
                )
            context.close()
        finally:
            browser.close()
    return out


def _items(params: Mapping[str, Any]) -> list[str]:
    """Item ids from GA4's pr1..prN (`id<id>~nm<name>~...`)."""
    ids = []
    for k, v in params.items():
        if re.fullmatch(r"pr\d+", k):
            fields = dict((f[:2], f[2:]) for f in str(v).split("~") if len(f) > 2)
            ids.append(fields.get("id") or fields.get("nm") or "")
    return [i for i in ids if i]


def analyze_journey(
    steps: Sequence[JourneyStep], *, start_host: str | None = None
) -> dict[str, Any]:
    """Findings and the funnel table (one row per step)."""
    findings: list[dict[str, Any]] = []

    def add(rule, severity, step, message, fix, evidence=None, tag_id=None):
        findings.append(
            {
                "stage": "funnel",
                "rule": rule,
                "severity": severity,
                "url": step.url if step else None,
                "tag_id": tag_id,
                "message": message,
                "fix": fix,
                "evidence": {"step": step.name if step else None, **(evidence or {})},
            }
        )

    rows = []
    cids: dict[str, list[tuple[str, str]]] = {}
    sids: dict[str, list[tuple[str, str]]] = {}
    items_by_step: dict[str, set[str]] = {}
    currencies: dict[str, set[str]] = {}
    prev_host = start_host
    uses_ga4 = any(e.kind == "ga4" for step in steps for e in step.entries)
    for step in steps:
        ga4 = [e for e in step.entries if e.kind == "ga4"]
        events = sorted({e.data["event"] for e in ga4})
        expected = _EXPECTED.get(step.name, ())
        missing = [e for e in expected if e not in events]
        host = (urlsplit(step.url).hostname or "").lower()
        rows.append(
            {
                "step": step.name,
                "url": step.url,
                "expected": list(expected),
                "events": events,
                "missing": missing,
                "hits": len([e for e in step.entries if e.kind in ("ga4", "meta")]),
                "error": step.error,
            }
        )
        if step.error:
            add(
                "funnel.step_failed",
                "medium",
                step,
                f"The '{step.name}' step could not run: {step.error}",
                "Check the step's URL or selector (pass explicit steps for this site).",
            )
            continue
        if not uses_ga4 and step.other_vendors:
            pass  # the flow is measured with other tools; GA4 events do not apply
        elif not ga4 and step.name != "add_to_cart":
            add(
                "funnel.step_untracked",
                "high",
                step,
                f"The '{step.name}' step sent no GA4 hit: the funnel has a hole here.",
                "Check the GTM container loads on this page.",
            )
        elif missing:
            sev = "high" if step.name in ("confirmation", "add_to_cart", "checkout") else "medium"
            add(
                "funnel.step_event_missing",
                sev,
                step,
                f"The '{step.name}' step did not send {', '.join(missing)} (sent: {', '.join(events) or 'nothing'}).",
                f"Push {', '.join(missing)} to the dataLayer at this step and fire the GA4 event tag on it.",
                {"missing": missing, "sent": events},
            )
        for e in ga4:
            p = e.data["params"]
            tag = e.data["tag_id"]
            if p.get("cid"):
                cids.setdefault(tag, []).append((step.name, str(p["cid"])))
            if p.get("sid"):
                sids.setdefault(tag, []).append((step.name, str(p["sid"])))
            if e.data["event"] in (
                "view_item",
                "add_to_cart",
                "view_cart",
                "begin_checkout",
                "purchase",
            ):
                items_by_step.setdefault(step.name, set()).update(_items(p))
                if p.get("cu"):
                    currencies.setdefault(str(p["cu"]), set()).add(step.name)
            if step.name == "confirmation" and e.data["event"] in ("page_view", "purchase"):
                ref = str(p.get("dr") or "")
                if PAYMENT_REFERRERS.search(ref):
                    add(
                        "funnel.payment_referrer",
                        "high",
                        step,
                        f"{tag} reports the thank-you page's referrer as {urlsplit(ref).hostname}: GA4 starts a new "
                        "session and credits the sale to the payment provider, not the campaign.",
                        "Add the payment provider to GA4's unwanted referrals (Admin > Data streams > Configure tag "
                        "settings > List unwanted referrals).",
                        {"referrer": urlsplit(ref).hostname},
                        tag_id=tag,
                    )
        if prev_host and host and host != prev_host and step.name != "add_to_cart":
            linker = "_gl" in dict(parse_qsl(urlsplit(step.url).query))
            if not linker:
                add(
                    "funnel.cross_domain_without_linker",
                    "medium",
                    step,
                    f"The flow moves from {prev_host} to {host} without the GA4 linker (_gl) in the URL.",
                    "Add both domains to GA4's cross-domain configuration, so the visitor keeps one client id.",
                    {"from": prev_host, "to": host},
                )
        prev_host = host or prev_host

    for tag, seen in cids.items():
        if len({c for _, c in seen}) > 1:
            changed = next(seen[i][0] for i in range(1, len(seen)) if seen[i][1] != seen[i - 1][1])
            add(
                "funnel.client_id_changed",
                "high",
                next((s for s in steps if s.name == changed), None),
                f"{tag}'s client id changed at the '{changed}' step: GA4 sees two visitors, and the conversion "
                "loses its source.",
                "Check the cookie domain and cross-domain linker for this step's host.",
                {"steps": [n for n, _ in seen]},
                tag_id=tag,
            )
    for tag, seen in sids.items():
        if len({c for _, c in seen}) > 1:
            changed = next(seen[i][0] for i in range(1, len(seen)) if seen[i][1] != seen[i - 1][1])
            add(
                "funnel.session_changed",
                "high",
                next((s for s in steps if s.name == changed), None),
                f"{tag}'s session id changed at the '{changed}' step: the conversion lands in a new session.",
                "Look for a referrer (payment provider, other domain) or a cookie reset at this step.",
                {"steps": [n for n, _ in seen]},
                tag_id=tag,
            )
    if len(currencies) > 1:
        add(
            "funnel.currency_changed",
            "medium",
            None,
            "The flow sends more than one currency: "
            + ", ".join(f"{c} ({'/'.join(sorted(s))})" for c, s in currencies.items())
            + ".",
            "Send one currency for the whole flow.",
            {"currencies": {c: sorted(s) for c, s in currencies.items()}},
        )
    product_items = items_by_step.get("product", set())
    for name in ("add_to_cart", "cart", "checkout", "confirmation"):
        later = items_by_step.get(name)
        if product_items and later and not (product_items & later):
            add(
                "funnel.item_id_changed",
                "medium",
                next((s for s in steps if s.name == name), None),
                f"The '{name}' step sends item ids {', '.join(sorted(later)[:3])}, none of which match the product "
                f"page's ({', '.join(sorted(product_items)[:3])}): item reports split one product in two.",
                "Use the same item_id (SKU) in every ecommerce event.",
                {"product": sorted(product_items), name: sorted(later)},
            )
    return {"steps": rows, "findings": findings}
