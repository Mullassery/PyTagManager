"""Tag timeline: everything that happened on a page in order, and the checks
only a browser-side audit can make.

`capture_timeline()` loads a page in a real browser and records, with one
clock:

* every GA4 hit (`/g/collect`, including batched hits and hits to a
  server-side GTM host) and Meta pixel hit (`/tr`), *every time*, with its
  parameters; nothing is de-duplicated;
* every `dataLayer.push` (also after GTM takes over `push`);
* cookie and `localStorage` / `sessionStorage` writes (key and value length
  only; values are never recorded);
* URL changes (`pushState` / `replaceState`).

The analyzers then answer what GTM Preview does not:

* **Firing order** (`order.read_before_set`): a hit sent a parameter empty,
  and the value it should have read was pushed to the dataLayer or written
  to a cookie/storage *after* the hit fired.
* **Duplicate values** (`duplicate.event_sent_twice`,
  `duplicate.transaction_id_reused`, `duplicate.meta_event_twice`): the
  same event with the same values sent more than once in one page load.
* **Which path each tag takes**: direct to the vendor, or through a
  server-side GTM host, as `pytagmanager.client_tags.v1` for the overlap
  check with PyTagShield (`client_tags_from_timeline`).
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

GOOGLE_COLLECT_HOSTS = ("google-analytics.com", "analytics.google.com")
META_HOSTS = ("facebook.com", "facebook.net")

# Parameters that describe the hit rather than the event's values; ignored
# when comparing two hits.
_VOLATILE = {
    "_et",
    "_s",
    "_p",
    "_z",
    "_ss",
    "_fv",
    "_nsi",
    "_c",
    "_ee",
    "_eu",
    "_tu",
    "_gaz",
    "_dbg",
    "sid",
    "sct",
    "seg",
    "gcs",
    "gcd",
    "dma",
    "dma_cps",
    "tfd",
    "npa",
    "are",
    "frm",
    "pscdl",
    "_r",
    "_uip",
    "ngs",
    "ecid",
    "uaa",
    "uab",
    "uafvl",
    "uamb",
    "uam",
    "uap",
    "uapv",
    "uaw",
    "tag_exp",
    "gtm",
    "richsstsse",
    "_prs",
    "ul",
    "sr",
    "cid",
    "v",
    "_gsid",
    "ts",
    "rqm",
    "it",
}
# Meta pixel parameters that change per hit.
_META_VOLATILE = {
    "ts",
    "rqm",
    "it",
    "sw",
    "sh",
    "v",
    "r",
    "a",
    "ec",
    "o",
    "fbp",
    "coo",
    "cdl",
    "dl",
    "rl",
}
_EMPTY = {"", "undefined", "null", "(not set)", "nan", "[object object]"}

_INIT_SCRIPT = r"""
(() => {
  if (window.__ptmTimeline) return;
  const tl = window.__ptmTimeline = [];
  const log = (kind, data) => { try { tl.push(Object.assign({t: Date.now(), kind}, data)); } catch (e) {} };
  const plain = (v) => {
    try {
      const out = JSON.parse(JSON.stringify(v, (k, x) => typeof x === 'function' ? undefined : x));
      return (v && Object.prototype.toString.call(v) === '[object Arguments]') ? {gtag: Array.from(v).map(plain)} : out;
    } catch (e) { return String(v); }
  };
  const wrap = (dl) => {
    if (!Array.isArray(dl) || dl.__ptm) return dl;
    Object.defineProperty(dl, '__ptm', {value: true});
    for (const item of dl) log('datalayer', {value: plain(item), preexisting: true});
    // GTM replaces dataLayer.push with its own function, which calls the push
    // it read earlier (our wrapper). Each wrapper is created once per push
    // function, and a depth counter logs each push once however deep the
    // chain goes, so nothing recurses or is logged twice.
    let depth = 0;
    const wrappers = new WeakMap();
    const logged = (fn) => {
      if (!wrappers.has(fn)) {
        wrappers.set(fn, function (...args) {
          if (depth === 0) for (const a of args) log('datalayer', {value: plain(a)});
          depth++;
          try { return fn.apply(dl, args); } finally { depth--; }
        });
      }
      return wrappers.get(fn);
    };
    let inner = dl.push;
    Object.defineProperty(dl, 'push', {
      configurable: true,
      get() { return logged(inner); },
      set(fn) { inner = fn; },
    });
    return dl;
  };
  let current = window.dataLayer ? wrap(window.dataLayer) : undefined;
  try {
    Object.defineProperty(window, 'dataLayer', {configurable: true, get() { return current; }, set(v) {
      if (current && Array.isArray(current) && v !== current) {
        const started = current.some((x) => x && x['gtm.start']);
        log('datalayer_reset', {lost: current.length, after_gtm_start: started});
      }
      current = wrap(v);
    }});
  } catch (e) {}
  try {
    const desc = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie');
    Object.defineProperty(document, 'cookie', {
      configurable: true,
      get() { return desc.get.call(document); },
      set(v) {
        const pair = String(v).split(';')[0]; const i = pair.indexOf('=');
        log('cookie', {key: (i < 0 ? pair : pair.slice(0, i)).trim(), length: i < 0 ? 0 : pair.length - i - 1});
        return desc.set.call(document, v);
      },
    });
  } catch (e) {}
  try {
    const setItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (k, v) {
      log(this === window.sessionStorage ? 'session_storage' : 'local_storage', {key: String(k), length: String(v).length});
      return setItem.call(this, k, v);
    };
  } catch (e) {}
  for (const name of ['pushState', 'replaceState']) {
    const orig = history[name];
    history[name] = function (...args) { const r = orig.apply(this, args); log('url', {url: location.href, via: name}); return r; };
  }
  log('url', {url: location.href, via: 'load'});
})();
"""


@dataclass(frozen=True)
class TimelineEntry:
    t: int  # Unix milliseconds
    kind: str  # "ga4", "meta", "datalayer", "cookie", "local_storage", "session_storage", "url"
    data: Mapping[str, Any]


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str
    message: str
    evidence: Mapping[str, Any] = field(default_factory=dict)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _on(host: str, domains: Iterable[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def parse_hit(url: str, post_data: str | None = None) -> list[dict[str, Any]]:
    """GA4 or Meta hits in one request (a GA4 request can batch several
    events, one per body line). Each hit has `vendor`, `tag_id`, `event`,
    `params` and `via` (`direct`, or the server-side GTM host)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    shared = dict(parse_qsl(parts.query, keep_blank_values=True))
    if _on(host, ("doubleclick.net",)):
        return []  # Google Signals copies of a hit already counted, not a second path
    if parts.path.endswith("/g/collect") and shared.get("tid", "").startswith("G-"):
        via = "direct" if _on(host, GOOGLE_COLLECT_HOSTS) else host
        lines = [ln for ln in (post_data or "").splitlines() if ln.strip()] or [""]
        hits = []
        for line in lines:
            params = {**shared, **dict(parse_qsl(line, keep_blank_values=True))}
            hits.append(
                {
                    "vendor": "ga4",
                    "tag_id": f"ga4:{params['tid']}",
                    "event": params.get("en", ""),
                    "params": params,
                    "via": via,
                }
            )
        return hits
    if parts.path.rstrip("/").endswith("/tr") and _on(host, META_HOSTS):
        params = {**shared, **dict(parse_qsl(post_data or "", keep_blank_values=True))}
        if params.get("id"):
            return [
                {
                    "vendor": "meta",
                    "tag_id": f"meta:{params['id']}",
                    "event": params.get("ev", ""),
                    "params": params,
                    "via": "direct",
                }
            ]
    return []


@dataclass(frozen=True)
class PageCapture:
    url: str
    final_url: str
    status: int | None
    html: str
    entries: tuple[TimelineEntry, ...]
    error: str | None = None
    viewport: str = "desktop"
    title: str = ""
    # interaction_probe.probe_page() result, when probed
    probe: Mapping[str, Any] | None = None
    # interaction_probe.click_probe() result, when clicking was enabled
    clicks: Mapping[str, Any] | None = None
    # interaction_probe.scroll_probe() / hover_probe() results, when probed
    scroll: Mapping[str, Any] | None = None
    hover: Mapping[str, Any] | None = None
    # The timeline of a reload in the same session (order pages)
    reload_entries: tuple[TimelineEntry, ...] | None = None
    # For the passive security scan: the document's response headers and
    # Set-Cookie values, every URL requested, and responses carrying CORS
    # headers ({"url", "headers"}).
    document_headers: Mapping[str, str] | None = None
    set_cookies: tuple[str, ...] = ()
    requests: tuple[str, ...] = ()
    cors_responses: tuple[Mapping[str, Any], ...] = ()
    # Tag, container and other vendors' requests that failed or were blocked
    # ({"url", "error"})
    failed_hits: tuple[Mapping[str, Any], ...] = ()

    @property
    def data_layer(self) -> list[Any]:
        """The dataLayer pushes, in order (what `window.dataLayer` held)."""
        return [e.data.get("value") for e in self.entries if e.kind == "datalayer"]


def _entries(
    network: list[TimelineEntry], in_page: list[Mapping[str, Any]]
) -> tuple[TimelineEntry, ...]:
    entries = network + [
        TimelineEntry(
            int(e.get("t", 0)),
            e.get("kind", "?"),
            {k: v for k, v in e.items() if k not in ("t", "kind")},
        )
        for e in in_page
    ]
    return tuple(sorted(entries, key=lambda e: e.t))


def capture_pages(
    urls: Sequence[str],
    *,
    headless: bool = True,
    wait_until: str = "load",
    wait_ms: int = 3000,
    actions: Sequence[Mapping[str, str]] = (),
    viewport: str = "desktop",
    probe: bool = False,
    click: bool = False,
    reload_urls: Sequence[str] = (),
    gpc: bool = False,
) -> list[PageCapture]:
    """Loads each URL in one browser (a fresh context per page, so cookies
    from one page do not change the next) and returns its tag timeline and
    rendered HTML.

    - `viewport`: a name from `interaction_probe.VIEWPORTS` (`desktop`,
      `tablet`, `mobile`), with that device's size, touch and user agent.
    - `probe`: list the interactive elements and how observable they are;
      `click`: also click the safe ones (buttons outside forms, in-page
      links) and record what was tracked. Clicking changes the site's state
      for this session; it is off by default.
    - `reload_urls`: reload these pages in the same session afterwards and
      record the reload's timeline (order pages: a purchase must not be sent
      again on refresh).
    - `gpc`: browse with Global Privacy Control on (the `Sec-GPC: 1` header
      and `navigator.globalPrivacyControl`), and make no consent choice.
    - `actions` (`{"click": selector}` or `{"goto": url}`) run after each
      load, each followed by `wait_ms`.

    A page that fails to load is returned with `error`."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "The tag timeline needs Playwright: `pip install pytagmanager[diagnostics]` "
            "and `playwright install chromium`."
        ) from exc
    from pytagmanager.observability.analytics_requests import other_tracking_vendor
    from pytagmanager.runtime import interaction_probe

    device = dict(interaction_probe.VIEWPORTS[viewport])
    reload_set = {u.rstrip("/") for u in reload_urls}
    captures: list[PageCapture] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless)
        try:
            for url in urls:
                network: list[TimelineEntry] = []
                requested: list[str] = []
                cors: list[dict[str, Any]] = []

                def on_response(response, cors=cors) -> None:
                    try:
                        headers = response.headers
                    except Exception:
                        return
                    if "access-control-allow-origin" in headers:
                        cors.append({"url": response.url, "headers": dict(headers)})

                failed: list[dict[str, Any]] = []

                def on_failed(request, failed=failed) -> None:
                    if (
                        parse_hit(request.url, None)
                        or re.search(r"/(gtm\.js|gtag/js)\b", request.url)
                        or other_tracking_vendor(request.url)
                    ):
                        failed.append(
                            {"url": request.url[:200], "error": request.failure or "failed"}
                        )

                def on_request(request, network=network, requested=requested) -> None:
                    requested.append(request.url)
                    try:
                        body = request.post_data
                    except Exception:  # binary bodies
                        body = None
                    for hit in parse_hit(request.url, body):
                        network.append(TimelineEntry(int(time.time() * 1000), hit["vendor"], hit))

                context = browser.new_context(
                    **device, **({"extra_http_headers": {"Sec-GPC": "1"}} if gpc else {})
                )
                try:
                    if gpc:
                        context.add_init_script(
                            "Object.defineProperty(Navigator.prototype, 'globalPrivacyControl', {get: () => true});"
                        )
                    context.add_init_script(_INIT_SCRIPT)
                    page = context.new_page()
                    page.on("request", on_request)
                    page.on("response", on_response)
                    page.on("requestfailed", on_failed)
                    response = page.goto(url, wait_until=wait_until)
                    doc_headers, cookies = None, ()
                    if response is not None:
                        try:
                            arr = response.headers_array()
                            doc_headers = {h["name"].lower(): h["value"] for h in arr}
                            cookies = tuple(
                                h["value"] for h in arr if h["name"].lower() == "set-cookie"
                            )
                        except Exception:
                            doc_headers = dict(response.headers)
                    page.wait_for_timeout(wait_ms)
                    for action in actions:
                        if "click" in action:
                            page.click(action["click"])
                        elif "goto" in action:
                            page.goto(action["goto"], wait_until=wait_until)
                        page.wait_for_timeout(wait_ms)
                    entries = _entries(network, page.evaluate("window.__ptmTimeline || []"))
                    html, title, final_url = page.content(), page.title(), page.url
                    probed = (
                        interaction_probe.probe_page(page, max_elements=150)
                        if probe or click
                        else None
                    )
                    count = lambda network=network: len(network)  # noqa: E731
                    scrolled = hovered = None
                    if probed:
                        hovered = interaction_probe.hover_probe(page, probed)
                        scrolled = interaction_probe.scroll_probe(page, hit_count=count)
                    clicks = None
                    if click and probed:
                        clicks = interaction_probe.click_probe(page, probed, hit_count=count)
                    reloaded = None
                    if url.rstrip("/") in reload_set or final_url.rstrip("/") in reload_set:
                        mark = len(network)
                        page.goto(final_url, wait_until=wait_until)  # same session: a refresh
                        page.wait_for_timeout(wait_ms)
                        reloaded = _entries(
                            network[mark:], page.evaluate("window.__ptmTimeline || []")
                        )
                    captures.append(
                        PageCapture(
                            url,
                            final_url,
                            response.status if response else None,
                            html,
                            entries,
                            viewport=viewport,
                            title=title,
                            probe=probed,
                            clicks=clicks,
                            reload_entries=reloaded,
                            scroll=scrolled,
                            hover=hovered,
                            document_headers=doc_headers,
                            set_cookies=cookies,
                            requests=tuple(requested),
                            cors_responses=tuple(cors),
                            failed_hits=tuple(failed),
                        )
                    )
                except Exception as exc:  # one page must not stop the audit
                    captures.append(
                        PageCapture(
                            url,
                            url,
                            None,
                            "",
                            (),
                            f"{type(exc).__name__}: {exc}",
                            viewport=viewport,
                        )
                    )
                finally:
                    context.close()
        finally:
            browser.close()
    return captures


def capture_timeline(url: str, **options: Any) -> list[TimelineEntry]:
    """The tag timeline of one page, oldest first (see `capture_pages`)."""
    capture = capture_pages([url], **options)[0]
    if capture.error:
        raise RuntimeError(capture.error)
    return list(capture.entries)


def _flatten(value: Any, prefix: str = "") -> Iterable[tuple[str, Any]]:
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield from _flatten(v, f"{prefix}{k}.")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _flatten(v, f"{prefix}{i}.")
    else:
        yield prefix[:-1], value


def _param_name(key: str) -> str | None:
    """The data name behind a GA4 parameter (`ep.transaction_id` ->
    `transaction_id`, `cu` -> `currency`, `uid` -> `user_id`)."""
    for p in ("ep.", "epn.", "up.", "upn."):
        if key.startswith(p):
            return key[len(p) :]
    return {"cu": "currency", "uid": "user_id"}.get(key)


def check_order(entries: Sequence[TimelineEntry]) -> list[Finding]:
    """`order.read_before_set`: a hit sent a parameter empty, and a value
    under the same name was pushed to the dataLayer, or a cookie/storage key
    of that name was written, after the hit."""
    findings: list[Finding] = []
    seen: set[tuple[str, str, str]] = set()
    for i, entry in enumerate(entries):
        if entry.kind != "ga4":
            continue
        for key, value in entry.data["params"].items():
            name = _param_name(key)
            if not name or str(value).strip().lower() not in _EMPTY:
                continue
            for later in entries[i + 1 :]:
                source = None
                if later.kind == "datalayer":
                    for path, v in _flatten(later.data.get("value")):
                        if (
                            path.split(".")[-1] == name
                            and v not in (None, "")
                            and str(v).lower() not in _EMPTY
                        ):
                            source = f"dataLayer.push ({path})"
                            break
                elif (
                    later.kind in ("cookie", "local_storage", "session_storage")
                    and later.data.get("key") == name
                    and later.data.get("length", 0) > 0
                ):
                    source = f"{later.kind.replace('_', ' ')} '{name}'"
                if source:
                    marker = (entry.data["tag_id"], entry.data["event"], name)
                    if marker not in seen:
                        seen.add(marker)
                        findings.append(
                            Finding(
                                "order.read_before_set",
                                "high",
                                f"{entry.data['tag_id']} sent '{entry.data['event']}' with {name} empty; "
                                f"the value arrived {later.t - entry.t} ms later in {source}. The tag fired "
                                "before its data was ready: fire it on the push that carries the value, or "
                                "push the value first.",
                                {
                                    "hit_at": entry.t,
                                    "set_at": later.t,
                                    "parameter": key,
                                    "source": source,
                                },
                            )
                        )
                    break
    return findings


def _signature(hit: Mapping[str, Any]) -> tuple:
    volatile = _VOLATILE if hit["vendor"] == "ga4" else _META_VOLATILE
    return (
        hit["tag_id"],
        hit["event"],
        tuple(sorted((k, v) for k, v in hit["params"].items() if k not in volatile)),
    )


def check_duplicates(entries: Sequence[TimelineEntry]) -> list[Finding]:
    """The same event with the same values sent more than once."""
    findings: list[Finding] = []
    hits = [e for e in entries if e.kind in ("ga4", "meta")]

    first: dict[tuple, TimelineEntry] = {}
    reported: set[tuple] = set()
    for e in hits:
        sig = _signature(e.data)
        if sig in first and sig not in reported:
            reported.add(sig)
            critical = e.data["event"] in (
                "purchase",
                "Purchase",
                "generate_lead",
                "Lead",
                "sign_up",
            )
            findings.append(
                Finding(
                    "duplicate.event_sent_twice"
                    if e.kind == "ga4"
                    else "duplicate.meta_event_twice",
                    "high" if critical else "medium",
                    f"{e.data['tag_id']} received '{e.data['event']}' twice with the same values "
                    f"({e.t - first[sig].t} ms apart). Look for two tags, or one tag on two triggers.",
                    {
                        "first_at": first[sig].t,
                        "again_at": e.t,
                        "via": [first[sig].data["via"], e.data["via"]],
                    },
                )
            )
        first.setdefault(sig, e)

    by_txn: dict[tuple[str, str], list[TimelineEntry]] = {}
    for e in hits:
        txn = e.data["params"].get("ep.transaction_id")
        if e.kind == "ga4" and e.data["event"] == "purchase" and txn:
            by_txn.setdefault((e.data["tag_id"], txn), []).append(e)
    for (tag_id, txn), group in by_txn.items():
        if len(group) > 1 and len({_signature(g.data) for g in group}) > 1:
            findings.append(
                Finding(
                    "duplicate.transaction_id_reused",
                    "high",
                    f"{tag_id} received {len(group)} purchases with transaction_id {txn!r} and different values.",
                    {"at": [g.t for g in group]},
                )
            )
    return findings


def client_tags_from_timeline(entries: Sequence[TimelineEntry]) -> dict[str, Any]:
    """The tags the page sent straight to the vendor, as
    `pytagmanager.client_tags.v1` (hits through a server-side GTM host are
    one path, not two, and are left out)."""
    tags: dict[str, dict[str, Any]] = {}
    for e in entries:
        if e.kind not in ("ga4", "meta") or e.data["via"] != "direct":
            continue
        tag = tags.setdefault(
            e.data["tag_id"],
            {
                "tag_id": e.data["tag_id"],
                "events": [],
                "sends_event_id": False,
                "source": "runtime",
            },
        )
        if e.data["event"] and e.data["event"] not in tag["events"]:
            tag["events"].append(e.data["event"])
        if e.kind == "meta" and e.data["params"].get("eid"):
            tag["sends_event_id"] = True
    for tag in tags.values():
        tag["events"] = tag["events"] or ["*"]
    return {"schema": "pytagmanager.client_tags.v1", "tags": list(tags.values())}


def summarize(entries: Sequence[TimelineEntry]) -> dict[str, Any]:
    """Counts and the paths hits took, for reports."""
    hits = [e for e in entries if e.kind in ("ga4", "meta")]
    return {
        "hits": len(hits),
        "datalayer_pushes": sum(1 for e in entries if e.kind == "datalayer"),
        "storage_writes": sum(
            1 for e in entries if e.kind in ("cookie", "local_storage", "session_storage")
        ),
        "tags": sorted({e.data["tag_id"] for e in hits}),
        "paths": sorted({f"{e.data['tag_id']} via {e.data['via']}" for e in hits}),
    }


def to_dicts(items: Iterable[Any]) -> list[dict[str, Any]]:
    return [asdict(i) for i in items]


_ORDER_URL = re.compile(
    r"(order[-_/]?(confirm|complete|received|success|summary|details)|thank[-_]?you|thanks|receipt|"
    r"checkout|/cart\b|/basket\b|/bag\b|purchase[-_]?complete|payment[-_]?(success|complete)|/success\b)",
    re.IGNORECASE,
)
_CONFIRMATION = re.compile(
    r"(order[-_/ ]?(confirm|complete|received|success)|thank[-_ ]?you|thanks|receipt|purchase[-_ ]?complete|"
    r"payment[-_ ]?(success|complete)|/success\b)",
    re.IGNORECASE,
)


def order_page_kind(url: str, title: str = "") -> str | None:
    """`"confirmation"` (thank-you / receipt), `"order"` (cart, checkout)
    or None, from the URL path and the page title."""
    text = f"{urlsplit(url).path} {title}"
    if _CONFIRMATION.search(text):
        return "confirmation"
    if _ORDER_URL.search(text):
        return "order"
    return None


def _purchases(entries: Sequence[TimelineEntry]) -> list[TimelineEntry]:
    return [
        e
        for e in entries
        if (e.kind == "ga4" and e.data["event"] == "purchase")
        or (e.kind == "meta" and e.data["event"] == "Purchase")
    ]


def check_order_page(
    entries: Sequence[TimelineEntry],
    *,
    kind: str | None,
    reload_entries: Sequence[TimelineEntry] | None = None,
) -> list[Finding]:
    """Purchase tracking on order pages, and purchases anywhere else.

    - `order.purchase_missing` (high): a confirmation page sent no purchase.
    - `order.purchase_incomplete` (high): a GA4 purchase without
      transaction_id, value, currency or items.
    - `order.purchase_on_reload` (high): reloading the page sent the
      purchase again.
    - `order.purchase_outside_order_page` (medium): a purchase from a page
      that does not look like an order page (fine for single-page checkouts
      whose URL does not change; otherwise often a misfiring trigger).
    """
    findings: list[Finding] = []
    purchases = _purchases(entries)
    if kind is None:
        for e in purchases[:1]:
            findings.append(
                Finding(
                    "order.purchase_outside_order_page",
                    "medium",
                    f"{e.data['tag_id']} received a purchase from a page that is not an order or confirmation page.",
                    {"event": e.data["event"]},
                )
            )
        return findings
    if kind == "confirmation" and not purchases:
        findings.append(
            Finding(
                "order.purchase_missing",
                "high",
                "The order confirmation page sent no purchase event to any GA4 or Meta tag.",
                {
                    "hits": sorted(
                        {
                            e.data["tag_id"] + " " + e.data["event"]
                            for e in entries
                            if e.kind in ("ga4", "meta")
                        }
                    )
                },
            )
        )
    for e in purchases:
        if e.kind != "ga4":
            continue
        p = e.data["params"]
        missing = [
            name
            for name, keys in (
                ("transaction_id", ("ep.transaction_id",)),
                ("value", ("epn.value", "ep.value")),
                ("currency", ("cu", "ep.currency")),
                ("items", ("pr1",)),
            )
            if not any(str(p.get(k, "")).strip().lower() not in _EMPTY for k in keys)
        ]
        if missing:
            findings.append(
                Finding(
                    "order.purchase_incomplete",
                    "high",
                    f"{e.data['tag_id']} received a purchase without {', '.join(missing)}: revenue and "
                    "deduplication in GA4 depend on them.",
                    {"missing": missing},
                )
            )
    if reload_entries is not None:
        again = _purchases(reload_entries)
        if purchases and again:
            txn = {e.data["params"].get("ep.transaction_id") for e in again}
            findings.append(
                Finding(
                    "order.purchase_on_reload",
                    "high",
                    f"Reloading the page sent the purchase again ({len(again)} hit(s), transaction_id "
                    f"{', '.join(sorted(t for t in txn if t)) or 'not set'}): every refresh counts the order twice.",
                    {"reload_hits": [e.data["tag_id"] for e in again]},
                )
            )
    return findings


# GA4 collection limits and reserved names
# (https://support.google.com/analytics/answer/9267744).
_GA4_RESERVED_EVENTS = {
    "ad_activeview",
    "ad_click",
    "ad_exposure",
    "ad_query",
    "ad_reward",
    "adunit_exposure",
    "app_clear_data",
    "app_exception",
    "app_install",
    "app_remove",
    "app_store_refund",
    "app_store_subscription_cancel",
    "app_store_subscription_convert",
    "app_store_subscription_renew",
    "app_update",
    "app_upgrade",
    "dynamic_link_app_open",
    "dynamic_link_app_update",
    "dynamic_link_first_open",
    "error",
    "first_open",
    "first_visit",
    "in_app_purchase",
    "notification_dismiss",
    "notification_foreground",
    "notification_open",
    "notification_receive",
    "os_update",
    "session_start",
    "session_start_with_rollout",
    "user_engagement",
}
_GA4_RESERVED_PREFIX = ("_", "firebase_", "ga_", "google_", "gtag.")
_GA4_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def check_ga4_limits(entries: Sequence[TimelineEntry]) -> list[Finding]:
    """GA4 naming rules and limits, from the hits and the dataLayer.

    - `ga4.event_name_truncated` (medium): a dataLayer event name over 40
      characters whose first 40 characters were sent: GA4 reports the cut
      name, or drops it.
    - `ga4.invalid_event_name` (medium): reserved names and prefixes, or
      characters GA4 does not accept.
    - `ga4.limit_exceeded` (medium): more than 25 event parameters, a
      parameter name over 40 characters or a value over 100.
    """
    findings: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    pushed = {
        e.data["value"]["event"]
        for e in entries
        if e.kind == "datalayer"
        and isinstance(e.data.get("value"), dict)
        and isinstance(e.data["value"].get("event"), str)
    }
    for e in entries:
        if e.kind != "ga4":
            continue
        name, tag = e.data["event"], e.data["tag_id"]
        if (tag, name) in seen:
            continue
        seen.add((tag, name))
        long = sorted(p for p in pushed if len(p) > 40 and p[:40] == name)
        if long:
            findings.append(
                Finding(
                    "ga4.event_name_truncated",
                    "medium",
                    f"{tag} received '{name}', cut from the dataLayer event '{long[0]}' ({len(long[0])} characters; "
                    "GA4 allows 40).",
                    {"event": name, "pushed": long[0]},
                )
            )
        if (
            name in _GA4_RESERVED_EVENTS
            or name.startswith(_GA4_RESERVED_PREFIX)
            or not _GA4_NAME.match(name)
        ):
            findings.append(
                Finding(
                    "ga4.invalid_event_name",
                    "medium",
                    f"{tag} received the event name '{name}', which GA4 reserves or does not accept.",
                    {"event": name},
                )
            )
        params = e.data["params"]
        custom = [k for k in params if k.startswith(("ep.", "epn."))]
        problems = []
        if len(custom) > 25:
            problems.append(f"{len(custom)} event parameters (limit 25)")
        problems += [
            f"parameter name '{k.split('.', 1)[1][:50]}' over 40 characters"
            for k in custom
            if len(k.split(".", 1)[1]) > 40
        ]
        problems += [
            f"'{k.split('.', 1)[1]}' value over 100 characters"
            for k in custom
            if k.startswith("ep.") and len(str(params[k])) > 100
        ]
        if problems:
            findings.append(
                Finding(
                    "ga4.limit_exceeded",
                    "medium",
                    f"{tag} '{name}': "
                    + "; ".join(problems[:5])
                    + ". GA4 truncates or drops these.",
                    {"event": name, "problems": problems},
                )
            )
    return findings


_AD_HOSTS = re.compile(
    r"(facebook\.com/tr|googleadservices\.com|doubleclick\.net/pagead|googleads\.g\.doubleclick\.net|"
    r"analytics\.tiktok\.com|px\.ads\.linkedin\.com|bat\.bing\.com|ct\.pinterest\.com|"
    r"tr\.snapchat\.com|analytics\.twitter\.com|t\.co/i/adsct)",
    re.IGNORECASE,
)


def check_consent(
    default: Sequence[TimelineEntry],
    gpc: Sequence[TimelineEntry] | None,
    gpc_requests: Sequence[str] = (),
) -> list[Finding]:
    """Consent signals in the hits.

    - `consent.mode_missing` (info): GA4 hits without Consent Mode state
      (`gcs`/`gcd`): consent is not passed to Google.
    - `consent.ads_with_gpc` (medium): advertising requests while Global
      Privacy Control is on and no choice was made.
    - `consent.ad_storage_granted_with_gpc` (medium): GA4 hits that report
      ad_storage granted under GPC.
    """
    findings: list[Finding] = []
    without = sorted(
        {
            e.data["tag_id"]
            for e in default
            if e.kind == "ga4" and not (e.data["params"].get("gcs") or e.data["params"].get("gcd"))
        }
    )
    if without:
        findings.append(
            Finding(
                "consent.mode_missing",
                "info",
                f"{', '.join(without)} send hits without Consent Mode state (gcs/gcd).",
                {"tags": without},
            )
        )
    if gpc is not None:
        ads = sorted({re.sub(r"[?#].*", "", u)[:120] for u in gpc_requests if _AD_HOSTS.search(u)})
        if ads:
            findings.append(
                Finding(
                    "consent.ads_with_gpc",
                    "medium",
                    f"{len(ads)} advertising request(s) were sent with Global Privacy Control on and no consent "
                    "choice made; GPC is an opt-out of sale/sharing in several US states.",
                    {"requests": ads[:10]},
                )
            )
        granted = sorted(
            {
                e.data["tag_id"]
                for e in gpc
                if e.kind == "ga4" and re.match(r"^G1[1]", str(e.data["params"].get("gcs", "")))
            }
        )
        if granted:
            findings.append(
                Finding(
                    "consent.ad_storage_granted_with_gpc",
                    "medium",
                    f"{', '.join(granted)} report ad_storage granted (gcs G11x) while Global Privacy Control is on.",
                    {"tags": granted},
                )
            )
    return findings


def vendors(requests: Sequence[str], page_url: str) -> list[str]:
    """Third-party hosts the page requested."""
    own = ".".join((urlsplit(page_url).hostname or "").split(".")[-2:])
    hosts = {
        (urlsplit(u).hostname or "") for u in requests if u.startswith(("http://", "https://"))
    }
    return sorted(h for h in hosts if h and not (h == own or h.endswith("." + own)))


# What a page type is expected to send (GA4 recommended ecommerce events).
_EXPECTED = {
    "product": ("view_item", ("items",)),
    "cart": ("view_cart", ("items",)),
    "checkout": ("begin_checkout", ("items", "value", "currency")),
    "confirmation": ("purchase", ("transaction_id", "value", "currency", "items")),
}
_REQUIRED_KEYS = {
    "items": ("pr1",),
    "value": ("epn.value", "ep.value"),
    "currency": ("cu", "ep.currency"),
    "transaction_id": ("ep.transaction_id",),
}
_ECOMMERCE_REQUIRED = {
    "view_item": ("items",),
    "add_to_cart": ("items", "value", "currency"),
    "view_cart": ("items",),
    "begin_checkout": ("items",),
    "add_payment_info": ("items",),
    "add_shipping_info": ("items",),
}


def page_type(url: str, title: str = "", html: str = "") -> str | None:
    """product, cart, checkout, confirmation or None."""
    kind = order_page_kind(url, title)
    path = urlsplit(url).path.lower()
    if kind == "confirmation":
        return "confirmation"
    if re.search(r"/(cart|basket|bag)\b", path):
        return "cart"
    if "checkout" in path:
        return "checkout"
    if re.search(r"/(product|products|p|item|dp)/", path) or re.search(
        r'"@type"\s*:\s*"Product"', html or ""
    ):
        return "product"
    return None


def _has(params: Mapping[str, Any], field: str) -> bool:
    return any(str(params.get(k, "")).strip().lower() not in _EMPTY for k in _REQUIRED_KEYS[field])


def check_collection_gaps(pages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Data that is not collected, across the audited pages.

    `pages`: `{"url", "type", "entries", "failed_hits", "requests"}` per page.

    - `collection.page_untracked` (high): the page sent no GA4 or Meta hit.
      Not reported when no audited page uses GA4 or Meta and this one did
      send data to another analytics or advertising vendor.
    - `collection.tag_missing_on_page` (medium): a tag that fires on most
      audited pages did not fire here.
    - `collection.expected_event_missing` (medium): a product, cart or
      checkout page did not send its GA4 ecommerce event (confirmation
      pages: `order.purchase_missing`).
    - `collection.event_missing_fields` (medium): an ecommerce event without
      the fields GA4 needs for its reports (items, value, currency).
    - `collection.hit_failed` (medium): tag hits whose request failed or was
      blocked: the data never arrived.
    Returned as (url, rule, severity, message, evidence) dicts.
    """
    from pytagmanager.observability.analytics_requests import other_tracking_vendor

    out: list[dict[str, Any]] = []
    tagged = [p for p in pages if any(e.kind in ("ga4", "meta") for e in p["entries"])]
    counts: dict[str, int] = {}
    for p in tagged:
        for t in {e.data["tag_id"] for e in p["entries"] if e.kind in ("ga4", "meta")}:
            counts[t] = counts.get(t, 0) + 1
    common = {t for t, n in counts.items() if len(tagged) >= 3 and n / len(tagged) >= 0.6}
    for p in pages:
        hits = [e for e in p["entries"] if e.kind in ("ga4", "meta")]
        url = p["url"]
        if not hits:
            lost_urls = {f["url"] for f in p.get("failed_hits") or ()}
            others = sorted(
                {
                    v
                    for u in p.get("requests") or ()
                    if u[:200] not in lost_urls and (v := other_tracking_vendor(u))
                }
            )
            if others and not tagged:
                continue  # the site is measured with other tools
            out.append(
                {
                    "url": url,
                    "rule": "collection.page_untracked",
                    "severity": "high",
                    "message": f"The page sent no GA4 or Meta hit, unlike {len(tagged)} other audited page(s); "
                    f"it did send data to {', '.join(others)}."
                    if others
                    else "The page sent no GA4 or Meta hit: visits to it are not collected.",
                    "fix": "Check the page loads the GTM container (and that no error stops it).",
                    "evidence": {"other_vendors": others} if others else {},
                }
            )
            continue
        present = {e.data["tag_id"] for e in hits}
        for t in sorted(common - present):
            out.append(
                {
                    "url": url,
                    "rule": "collection.tag_missing_on_page",
                    "severity": "medium",
                    "message": f"{t} fires on {counts[t]} of {len(tagged)} audited pages, not on this one.",
                    "fix": "Check the tag's trigger conditions for this page.",
                    "evidence": {"tag": t},
                }
            )
        expected = _EXPECTED.get(p.get("type") or "")
        ga4 = [e for e in hits if e.kind == "ga4"]
        if (
            expected
            and p["type"] != "confirmation"
            and ga4
            and not any(e.data["event"] == expected[0] for e in ga4)
        ):
            out.append(
                {
                    "url": url,
                    "rule": "collection.expected_event_missing",
                    "severity": "medium",
                    "message": f"This {p['type']} page sent no '{expected[0]}' event: the ecommerce funnel has a gap here.",
                    "fix": f"Push '{expected[0]}' with its items to the dataLayer and send it with the GA4 tag.",
                    "evidence": {"type": p["type"], "event": expected[0]},
                }
            )
        reported: set[tuple[str, str]] = set()
        for e in ga4:
            need = _ECOMMERCE_REQUIRED.get(e.data["event"])
            key = (e.data["tag_id"], e.data["event"])
            if not need or key in reported:
                continue
            missing = [f for f in need if not _has(e.data["params"], f)]
            if missing:
                reported.add(key)
                out.append(
                    {
                        "url": url,
                        "rule": "collection.event_missing_fields",
                        "severity": "medium",
                        "message": f"{e.data['tag_id']} received '{e.data['event']}' without {', '.join(missing)}.",
                        "fix": "Send the ecommerce object with items (and value, currency) on this event.",
                        "evidence": {
                            "tag": e.data["tag_id"],
                            "event": e.data["event"],
                            "missing": missing,
                        },
                    }
                )
        lost = [f for f in p.get("failed_hits") or () if parse_hit(f["url"], None)]
        if lost:
            out.append(
                {
                    "url": url,
                    "rule": "collection.hit_failed",
                    "severity": "medium",
                    "message": f"{len(lost)} tag hit(s) failed or were blocked: that data never arrived.",
                    "fix": "Check the collection endpoint (and the server-side GTM host, if hits go through one).",
                    "evidence": {"failed": lost[:10]},
                }
            )
    return out


_ID_PARAM = re.compile(
    r"^(sid|sessionid|session_id|jsessionid|phpsessid|token|auth|access_token|ts|timestamp|cb|cachebuster|"
    r"rnd|rand|random|nonce|_|uuid|requestid|request_id)$",
    re.IGNORECASE,
)


def _price_total(params: Mapping[str, Any]) -> float | None:
    total, found = 0.0, False
    for k, v in params.items():
        if re.fullmatch(r"pr\d+", k):
            fields = dict((f[:2], f[2:]) for f in str(v).split("~") if len(f) > 2)
            try:
                price = float(fields["pr"])
            except (KeyError, ValueError):
                continue
            try:
                qty = float(fields.get("qt", 1))
            except ValueError:
                qty = 1.0
            total += price * qty
            found = True
    return total if found else None


def check_data_quality(
    entries: Sequence[TimelineEntry], *, observed_ms: int | None = None
) -> list[Finding]:
    """What makes the reports confusing: outliers and inflated metrics.

    - `data.engagement_time_outlier` (medium): a hit reports more engagement
      time (`_et`) than the visit lasted: page and session durations inflate.
    - `data.engaged_without_interaction` (low): hits mark the session engaged
      (`seg=1`) on a visit that never interacted: engagement rate inflates
      and bounce rate reads near zero.
    - `data.heartbeat` (medium): the same event repeats on a timer with no
      interaction, keeping sessions alive and stretching their duration.
    - `data.value_outlier` (high): an ecommerce value far from the sum of its
      items' prices (cents sent as units, tax or shipping counted twice).
    - `data.negative_value` (high): a negative value or price.
    - `data.high_cardinality_url` (medium): the page URL sent to GA4 carries
      session ids, tokens or cache busters: one page becomes thousands of
      rows, and reports hit "(other)".
    """
    findings: list[Finding] = []
    ga4 = [e for e in entries if e.kind == "ga4"]
    if not ga4:
        return findings
    start = min(e.t for e in entries)
    span = observed_ms if observed_ms is not None else (max(e.t for e in entries) - start) + 1000
    for e in ga4:
        try:
            et = int(e.data["params"].get("_et", 0))
        except ValueError:
            et = 0
        if et > max(span * 2, 10_000):
            findings.append(
                Finding(
                    "data.engagement_time_outlier",
                    "medium",
                    f"{e.data['tag_id']} '{e.data['event']}' reports {et} ms of engagement on a visit of about {span} ms.",
                    {"event": e.data["event"], "engagement_ms": et, "visit_ms": span},
                )
            )
            break
    interacted = any(e.kind in ("click", "scroll") for e in entries)
    engaged = sorted({e.data["tag_id"] for e in ga4 if str(e.data["params"].get("seg")) == "1"})
    if engaged and not interacted and span < 10_000:
        findings.append(
            Finding(
                "data.engaged_without_interaction",
                "low",
                f"{', '.join(engaged)} marked the session engaged (seg=1) within {span // 1000}s and with no interaction; "
                "a key event or a forced engagement on load inflates engagement rate.",
                {"tags": engaged},
            )
        )
    by_event: dict[tuple[str, str], list[int]] = {}
    for e in ga4:
        by_event.setdefault((e.data["tag_id"], e.data["event"]), []).append(e.t)
    for (tag, event), times in by_event.items():
        if event in ("page_view", "user_engagement", "scroll") or len(times) < 3:
            continue
        gaps = [times[i] - times[i - 1] for i in range(1, len(times))]
        if min(gaps) >= 1000 and max(gaps) - min(gaps) <= max(500, 0.2 * min(gaps)):
            findings.append(
                Finding(
                    "data.heartbeat",
                    "medium",
                    f"{tag} received '{event}' {len(times)} times every ~{sum(gaps) // len(gaps) // 1000}s without "
                    "interaction: timer events keep sessions alive and stretch session duration.",
                    {"tag": tag, "event": event, "count": len(times)},
                )
            )
    for e in ga4:
        p = e.data["params"]
        raw = p.get("epn.value", p.get("ep.value"))
        try:
            value = float(raw) if raw not in (None, "") else None
        except ValueError:
            value = None
        items = _price_total(p)
        if (value is not None and value < 0) or (items is not None and items < 0):
            findings.append(
                Finding(
                    "data.negative_value",
                    "high",
                    f"{e.data['tag_id']} '{e.data['event']}' sends a negative value or price.",
                    {"event": e.data["event"], "value": value, "items_total": items},
                )
            )
        elif value and items and (value / items > 10 or value / items < 0.1):
            findings.append(
                Finding(
                    "data.value_outlier",
                    "high",
                    f"{e.data['tag_id']} '{e.data['event']}' sends value {value:g} for items totalling {items:g}; "
                    "revenue reports will be off by this factor (cents sent as units?).",
                    {"event": e.data["event"], "value": value, "items_total": items},
                )
            )
    for e in ga4:
        dl = str(e.data["params"].get("dl", ""))
        noisy = sorted({k for k, _ in parse_qsl(urlsplit(dl).query) if _ID_PARAM.match(k)})
        if noisy:
            findings.append(
                Finding(
                    "data.high_cardinality_url",
                    "medium",
                    f"{e.data['tag_id']} receives page URLs with {', '.join(noisy)}: every visit becomes its own page "
                    "in reports.",
                    {"parameters": noisy},
                )
            )
            break
    return findings


def hit_volume_outliers(hits_by_url: Mapping[str, int]) -> list[tuple[str, int, float]]:
    """(url, hits, median) for pages sending far more hits than the rest."""
    counts = sorted(hits_by_url.values())
    if len(counts) < 3:
        return []
    median = counts[len(counts) // 2] or 1
    return [(u, n, median) for u, n in hits_by_url.items() if n >= 20 and n > 5 * median]


_GTM_AUTO_EVENTS = {
    "gtm.js": "Page load",
    "gtm.init": "Page load",
    "gtm.init_consent": "Page load",
    "gtm.dom": "Page load (DOM ready)",
    "gtm.load": "Page load (window loaded)",
    "gtm.click": "Button / element click (DOM)",
    "gtm.linkClick": "Link click",
    "gtm.formSubmit": "Form submission",
    "gtm.elementVisibility": "Element visibility",
    "gtm.scrollDepth": "Scroll depth",
    "gtm.timer": "Timer",
    "gtm.historyChange": "History change (SPA)",
    "gtm.historyChange-v2": "History change (SPA)",
    "gtm.video": "Video",
}


def tagging_methods(entries: Sequence[TimelineEntry]) -> dict[str, int]:
    """Tagging methods seen at runtime, from the events GTM and the site
    pushed: {method: count}. Events the site pushes itself (not gtm.*) are
    "dataLayer event"."""
    out: dict[str, int] = {}
    for e in entries:
        if e.kind != "datalayer" or not isinstance(e.data.get("value"), dict):
            continue
        ev = e.data["value"].get("event")
        if not isinstance(ev, str):
            continue
        method = _GTM_AUTO_EVENTS.get(ev) or (
            "GTM internal" if ev.startswith("gtm.") else "dataLayer event"
        )
        out[method] = out.get(method, 0) + 1
    return out
