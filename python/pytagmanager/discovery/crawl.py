from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pytagmanager import _core


def crawl_site(
    url: str,
    max_pages: int = 50,
    concurrency: int = 10,
    respect_robots: bool = True,
    rate_limit: float | None = None,
    headers: list[tuple[str, str]] | None = None,
    browser_mode: str = "off",
    *,
    snapshot_store: str | os.PathLike[str] | None = None,
    revalidate: bool = True,
) -> list[_core.Page]:
    """Crawl a site starting at `url`, returning one Page (URL, status,
    semantic DOM graph, structured `crawl_status`, and -- only when that
    page was rendered -- captured network requests/cookies) per visited
    page. Thin wrapper over the Rust extension -- all crawl logic
    (frontier, robots.txt, sitemap, fetching, DOM parsing, circuit
    breaking, browser escalation) lives in Rust, built on MudFish's
    crawling engine.

    `rate_limit` (requests/second) is unset by default, matching prior
    behavior; pass it when crawling a production site you don't control, to
    avoid tripping a WAF or getting rate-limited/blocked mid-crawl.
    `headers` (e.g. `[("Cookie", "session=...")]`) lets the crawler reach
    pages that require auth (staging basic-auth, a logged-in session).

    `browser_mode` is one of:
    - `"off"` (default): never render -- zero overhead, matches prior
      behavior exactly.
    - `"auto"`: render only pages whose static HTML looks like a
      near-empty client-rendered shell (a cheap heuristic -- see
      MudFish's `static_html_looks_js_dependent`), so a lightweight tag
      manager or SPA whose real content needs JS doesn't crawl as an
      empty page.
    - `"always"`: render every HTML page.

    This is a much lighter-weight render than `crawl_site_rendered()`
    below -- it waits for `load` plus a short settle period and captures
    basic network requests, but doesn't do console-log capture,
    screenshots, or interaction simulation. Use `--render` /
    `crawl_site_rendered()` when those are needed.

    `snapshot_store` (a directory; off by default) records the crawl in
    MudFish's snapshot format: every page reached, including robots-blocked
    and failed ones, with content hashes and stored bodies. With it,
    `revalidate` (default on) asks the server whether each stored page
    changed, so unchanged pages come back as `304` and are not downloaded
    again (`page.revalidated`). Their semantic graph is rebuilt from the
    stored body, so the analysis is identical. Browser renders are never
    reused: tags fire from scripts loaded from elsewhere (the GTM
    container), which can change while the page does not. Compare two
    recorded audits with `version_control.page_states.load_page_states()`,
    or with MudFish (`mudfish diff --store DIR`) and QuillSift
    (`extract_changed`) directly.
    """
    return _core.crawl(
        url,
        max_pages=max_pages,
        concurrency=concurrency,
        respect_robots=respect_robots,
        rate_limit_per_sec=rate_limit,
        headers=headers or [],
        browser_mode=browser_mode,
        snapshot_store=None if snapshot_store is None else os.fspath(snapshot_store),
        revalidate=revalidate,
    )


@dataclass(frozen=True)
class RenderedPage:
    """A `Page`-shaped result (`url`/`status`/`graph` -- duck-types with
    `_core.Page` for `recommend_for_graph`/`version_control.snapshot.
    build_snapshot`, which is all either one needs) built from a real
    browser render instead of the crawler's raw HTTP fetch, plus whatever
    optional render-mode observations (item 3/4/5) were requested."""

    url: str
    status: int
    graph: _core.SemanticGraph
    console_logs: tuple = ()
    network_requests: tuple = ()
    screenshots: object | None = None
    sniff: object | None = None
    interactions: tuple[object, ...] = ()
    # With `data_check=`: a `datacheck.DataCheckResult`, or the error text
    # when the check failed for this page.
    data_check: object | None = None
    data_check_error: str | None = None


def crawl_site_rendered(
    start_url: str,
    max_pages: int = 50,
    concurrency: int = 10,
    respect_robots: bool = True,
    rate_limit: float | None = None,
    headers: list[tuple[str, str]] | None = None,
    *,
    headless: bool = True,
    browser_name: str = "chromium",
    screenshot_dir: str | None = None,
    sniff_analytics: bool = False,
    simulate_interactions: bool = False,
    interaction_top_n: int = 5,
    snapshot_store: str | os.PathLike[str] | None = None,
    revalidate: bool = True,
    data_check: Mapping[str, object] | None = None,
) -> list[RenderedPage]:
    """Render-mode crawl (docs/ROADMAP.md Phase 1): uses the real Rust
    crawler purely for URL discovery (fast, robots/sitemap-aware -- exactly
    `crawl_site()` above), then re-fetches each discovered URL through a
    real browser (`runtime.renderer.render_page`) and rebuilds its semantic
    graph from the *rendered* HTML via `_core.parse_html()`, so
    client-rendered content that never appears in the raw HTTP response is
    visible to recommendations/export/diagnostics the same way it's visible
    to a real visitor.

    **Disclosed trade-off**: every discovered page is fetched twice (once
    by the Rust crawler for discovery, once by the browser for rendering).
    That's real, deliberate scope for this pass -- the alternative (a
    Rust-side "discover URLs without fetching bodies" mode) needs Rust
    changes explicitly deferred per `docs/ROADMAP.md`, which calls for
    reusing the Rust crawler as-is.

    `screenshot_dir`/`sniff_analytics`/`simulate_interactions` are each
    independently optional -- set none of them and this is just a rendered
    re-crawl; each one adds one more real browser pass per page when
    enabled, so cost scales with what's actually requested.

    `snapshot_store`/`revalidate` apply to the discovery crawl, as for
    `crawl_site()`: the store records each page's HTTP response, and
    unchanged pages are revalidated rather than downloaded again. Every
    page is still rendered.

    `data_check` (optional; needs `pytagmanager[quillsift]`) checks each
    page's tracked values against the values it shows: a dict of
    `datacheck.check_page_data()` keyword arguments, at least `model`
    (e.g. `{"model": "llama3.1", "provider": "ollama", "base_url":
    "http://localhost:11434", "allow_private": True, "cache": "./checks"}`).
    It turns on `sniff_analytics`, which reads the dataLayer.
    """
    from pytagmanager.recommend.heuristics import recommend_for_graph
    from pytagmanager.runtime.interactions import (
        simulate_interactions as _simulate_interactions,
    )
    from pytagmanager.runtime.renderer import render_page
    from pytagmanager.runtime.screenshots import capture_page_screenshots
    from pytagmanager.runtime.sniffer import sniff_page

    if data_check is not None:
        from pytagmanager.datacheck import _quillsift, check_page_data

        _quillsift()  # fail before crawling when QuillSift is missing
        if "model" not in data_check:
            raise ValueError("data_check needs a `model`")
        sniff_analytics = True

    discovered = crawl_site(
        start_url,
        max_pages=max_pages,
        concurrency=concurrency,
        respect_robots=respect_robots,
        rate_limit=rate_limit,
        headers=headers,
        snapshot_store=snapshot_store,
        revalidate=revalidate,
    )

    rendered_pages: list[RenderedPage] = []
    for page in discovered:
        result = render_page(page.url, headless=headless, browser_name=browser_name)
        graph = _core.parse_html(result.html, result.url)

        screenshots = None
        if screenshot_dir is not None:
            screenshots = capture_page_screenshots(
                result.url,
                Path(screenshot_dir),
                headless=headless,
                browser_name=browser_name,
            )

        sniff = None
        if sniff_analytics:
            sniff = sniff_page(result.url, headless=headless, browser_name=browser_name)

        interactions: tuple[object, ...] = ()
        if simulate_interactions:
            candidates = _top_selectors(recommend_for_graph(graph), interaction_top_n)
            if candidates:
                interactions = _simulate_interactions(
                    result.url,
                    candidates,
                    top_n=interaction_top_n,
                    headless=headless,
                    browser_name=browser_name,
                )

        checked = None
        check_error = None
        if data_check is not None and sniff is not None:
            try:
                checked = check_page_data(result.html, result.url, sniff.data_layer, **data_check)
            except Exception as exc:  # one page's failure must not stop the audit
                check_error = f"{type(exc).__name__}: {exc}"

        rendered_pages.append(
            RenderedPage(
                url=result.url,
                status=result.status,
                graph=graph,
                console_logs=result.console_logs,
                network_requests=result.network_requests,
                screenshots=screenshots,
                sniff=sniff,
                interactions=interactions,
                data_check=checked,
                data_check_error=check_error,
            )
        )

    return rendered_pages


def _top_selectors(recommendations: Sequence, top_n: int) -> list[str]:
    """The `top_n` highest-confidence recommendation selectors,
    deduplicated, order-preserving -- the "top-N heuristic candidates"
    `simulate_interactions` is bounded to per `docs/ROADMAP.md`."""
    ranked = sorted(recommendations, key=lambda rec: rec.confidence, reverse=True)
    selectors: list[str] = []
    for rec in ranked:
        if rec.selector not in selectors:
            selectors.append(rec.selector)
        if len(selectors) >= top_n:
            break
    return selectors
