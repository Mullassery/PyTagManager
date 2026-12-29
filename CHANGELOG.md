# Changelog

All notable changes to this project are documented here. Format loosely
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); this
project does not yet follow semantic versioning strictly (see
`docs/internal/ROADMAP_HONEST.md` for current version/PyPI status).

Entries below are derived from the actual git history and PyPI publish
notes, not reconstructed from memory — see `docs/internal/ROADMAP_HONEST.md` for the
authoritative, continuously-updated built-vs-not-built breakdown; this
file is a release-oriented complement to it, not a duplicate.

## [Unreleased]

### Added

- One vendor registry (`pytagmanager.providers`) replaces seven separate
  lists, so every scanner recognises the same vendors. A provider matches a
  request, parses it, identifies the account and classifies the event, with
  confidence, evidence and a rule version. Query, form, multipart and JSON
  bodies are read, and one request can belong to several providers. New
  vendors include Matomo on your own domain, Piano, Tealium, Ensighten, Adobe
  Target, ECID and Audience Manager, Adobe behind a first-party domain, X,
  Reddit, Spotify, RTB House, and marketing automation tools.
- `pytagmanager --providers FILE` and `registry.register()` add your own
  vendors without code changes. See `docs/PROVIDERS.md`.
- `scan-tags` also reports what it sees in network traffic, including iframes,
  with account IDs, confidence and failed requests. JSON output gains
  `network`, and `account_id`, `confidence` and `rule_version` per vendor.
- `site-audit` lists the marketing technology seen, with accounts and whether
  data was sent.
- GTM containers served from the site's own domain are detected by
  `scan-tags`, `diagnose`, `perf`, the red flags and the container audit.

- Opt-in audit history (`crawl --snapshot-store DIR`, `crawl_site(snapshot_store=)`):
  each crawl is recorded in a MudFish snapshot store through MudFish's own
  recorder. Repeat audits revalidate stored pages (`--no-revalidate` to turn
  off), so unchanged pages come back as `304` instead of downloads.
  `Page.revalidated`, `Page.content_sha256` and `Page.snapshot_run_id` are new.
  Renders are never reused.
- `diff --snapshot-store DIR [--before --after]` and
  `version_control.page_states.load_page_states()`: removed, added and changed
  pages are labelled with what happened at the HTTP level (404, blocked,
  redirected, no longer linked, not reached in a capped audit). A capped audit
  is called out. `diff_snapshots(..., page_states=)` and the new `CrawlDiff`
  fields default to the previous behaviour.
- Optional tracking-data accuracy check (`pytagmanager[quillsift]`,
  `pytagmanager.datacheck`, `crawl --render --data-check-model`): compares the
  values a page shows, read with QuillSift, with its dataLayer values (GA4
  ecommerce by default) and reports `match` / `mismatch` / `not_on_page` /
  `not_tracked`. `--data-check-cache` reuses results for unchanged pages.

- `site-audit`: one audit across the family with one report. URLs (MudFish),
  content (QuillSift, optional), browser tagging, server-side tagging
  (PyTagShield manifest, optional) and performance (Lighthouse CI, optional).
  Findings share one shape and ranking. `--previous` marks findings new,
  still open or resolved and compares Lighthouse medians
  (`lighthouse.regressed`). `--fail-on` gates CI.
- `site-audit` reports lead with an overview (possible / done / not done
  correctly), what was fixed since the last audit, and tagging issues in four
  groups: missing, too many, conflicting, present but not configured.
- Reruns: a stable identity per finding; fixed only when the page was audited
  again; reopened findings; how long each has been open; the previous audit's
  pages are audited first.
- Red flags with their evidence: several GA4 measurement ids, several or
  doubled GTM containers, gtag.js and GTM on one id, page_view twice,
  Universal Analytics still sending, debug or test events in production, the
  dataLayer overwritten, the container failing to load, `undefined` values.
- Conversion flow in one session (home to thank-you page): events per step,
  client and session ids, item ids, currency, cross-domain linker, payment
  provider as referrer.
- Order and thank-you pages: purchase missing, incomplete or resent on reload.
- Viewports (desktop, tablet, mobile), elements by page region and fold,
  hover menus, scroll tracking, sampled clicks, how elements can be targeted.
- Tagging methods: from GTM's runtime events and from the web container's
  triggers (CSS selector, class, id, text, div, data attribute), with
  fragile-trigger findings.
- Data not collected and confusing data: untracked pages, funnel gaps, failed
  hits, engagement and value outliers, heartbeats, high-cardinality URLs.
- GA4 naming limits, Consent Mode state and a Global Privacy Control run.
- Passive security (forms, PII in hits, CORS, headers, cookies) and SEO
  (QuillSift content parse) stages; sitemap and subdomain inventory.
- PyTagShield's server container lint in the server stage.
- `runtime.tag_timeline`: every GA4/Meta hit in order, including batched hits
  and hits through a server-side GTM host, with dataLayer pushes and
  cookie/storage writes (keys and lengths only). Checks: firing order
  (`order.read_before_set`) and duplicate values
  (`duplicate.event_sent_twice`, `duplicate.transaction_id_reused`,
  `duplicate.meta_event_twice`).
- `pytagmanager.overlap`: the browser/server overlap check shared with
  PyTagShield (same vectors), and `client_tags_from_container` for web GTM
  exports.

### Removed

- The live-Ollama tests, which failed whenever no local model was running.

### Changed

- MudFish crates are pinned to an unreleased commit (MudFish#16) until
  MudFish#13-#16 are released; this PR stays a draft until then.

### Fixed

- `site-audit` no longer reports a page as untracked when it is measured with
  a tool it did not know, such as Piano or a self-hosted Matomo.
- `site-audit` no longer reports a tag request as failed when the browser marks
  it aborted after a `204` answer.
- `scan-tags` ignores commented-out snippets and vendor URLs quoted inside
  another URL. A pixel's script plus its init call is one install, so only a
  second account is reported as a duplicate.
- Vendor domains match whole domains, not parts of a host name. In the consent
  audit, `bing.com` pages other than the Microsoft Ads endpoints are no longer
  advertising.
- The ingest endpoint over TLS no longer stops for everyone while one client
  connects and stays silent. The handshake now runs in that client's own thread
  and is given up after 10 seconds of silence.
- Wrong results in `diagnose` and `site-audit`:
  - A site measured with another analytics tool is no longer reported as
    missing GA4 (`missing_ga4_request`, `collection.page_untracked`,
    `funnel.step_untracked`) when its own tracking request was sent.
  - `parameter_loss` understands GA4's parameter names (`cu`, `epn.`, `up.`)
    and the `ecommerce` object of a GTM push, as does
    `ecommerce_missing_parameters`.
  - GA4 events sent in a POST body, including batches, are read.
  - A GA4 request that was blocked, failed or answered with an error is
    reported as `ga4_request_failed` instead of counting as delivered.
  - `duplicate_analytics_request` needs the same event twice; different events
    from one action, and `gtm.js` loads, are not duplicates.
- New `diagnose` finding `parameter_altered`: a value that reached GA4
  different from the dataLayer's.

## [0.8.0] - 2026-12-14

### Added

- `gtm inspect` audits many more tagging mistakes: GA4 naming rules, ecommerce
  fields, duplicate `page_view`, malformed/`UA-` Measurement IDs, Custom Event
  and regex trigger errors, disabled built-ins, dataLayer path/version and
  Custom JS mistakes, Custom HTML pitfalls, consent and PII risks, tag
  sequencing and schedules, trigger groups, unlimited timers, Google tags
  re-fired on History Change, missing custom templates, and Measurement IDs
  resolved through Constants and (nested) Lookup/RegEx tables, tag firing
  options, link/form trigger "Wait for Tags" and "Check Validation",
  workspace drafts and GTM environments (`--environments`), custom template
  fields, success callbacks and permissions, and variable reference loops.
  Each finding carries a title, impact and fix steps
  (`pytagmanager.gtm.EXPLANATIONS`); text output is grouped by severity, with
  `--brief`, `--min-severity` and `--fail-on`. Gap analysis in
  `docs/GTM_AUDIT.md`.

### Fixed

- `gtm inspect` no longer reports GTM's built-in triggers (All Pages,
  Initialization, Consent Initialization) as missing, counts trigger-group
  members as used, reads nested GA4
  parameters, counts blocking triggers as used, matches variable names
  exactly, and only reports duplicate Measurement IDs across Google tags.

### Changed

- The Squid-CRM findings contract is named after its repository: CLI
  `pytagmanager squid-crm manifest|findings`, package `pytagmanager.squid_crm`,
  schema `schemas/squid-crm/v1/tag-finding.schema.json`, docs
  `docs/SQUID_CRM_FINDINGS.md` and contract id
  `pytagmanager.squid_crm.tag-finding.v1` (still proposed, no live consumer).
  `pytagmanager squid …` and `import pytagmanager.squid` keep working
  (hidden alias; the import emits a `DeprecationWarning`).

## [0.7.0] - 2026-12-07

### Added
- `ConsentTagAuditor` (`pytagmanager.cmp`): maps observed requests to tag,
  vendor and purpose, and checks them against the session's `consent.v1`
  record. Reports tags fired against consent, without known consent, without
  a record, with an undeclared purpose, or unmapped.
- `cmp audit --consent-record/--tag-map`, and `cmp tags REPORT.json` to
  re-check a saved audit (exits 1 on a high-severity finding).

## [0.6.1] - 2026-12-07

### Fixed
- The PyTagShield forwarder now sends the canonical `event_id`, which
  PyTagShield 0.4+ keeps as its own id and passes to PyCustomerHub as
  `messageId`, so one event dedupes on every hop.
- PyTagShield's `unrouted` status (no route matched) is reported as not
  forwarded and not transient, instead of "unexpected ingest status".

### Changed
- Enforced a 70% Python coverage floor in CI (verified baseline: 78%).
- Added line/branch coverage measurement (`pytest-cov`) to CI.
- Documented that all seven Phase 1.8 CTA objectives now export as specific
  events across GA4, Segment, Snowplow, Tealium, RudderStack, and Adobe.
- Formatted the Python tree with `ruff format`, cleaned all lint findings, and
  wired `ruff check` / `ruff format --check` into CI.

### Added
- CMP audit reads documented Didomi user status (`getCurrentUserStatus`) and
  preserves purpose/vendor IDs without storing the Didomi consent string or
  inventing a category mapping.
- Ecosystem integration matrix and security/gap register in
  `ECOSYSTEM_INTEGRATION.md`, with executable PyTagShield contract checks.
- macOS CI contract job for `pytagshield==0.2.0`; PyTagShield's own Linux
  packaging remains a documented gap (macOS arm64 wheel only, no sdist).
- PyTagManager source distribution now builds and clean-installs with the
  bundled SDK asset; tested locally on macOS arm64 and added to the Linux CI
  package job (remote workflow run not yet observed).
- Proposed Squid-CRM findings contract v1: `pytagmanager squid manifest` and
  `pytagmanager squid findings` emit a versioned `tagManagerFinding`
  object/field manifest, stable finding records, JSON Schema and lookup/upsert
  write plan. No live Squid-CRM metadata or records were written.
- SDR-driven validation v1: `diagnose --sdr` loads JSON/CSV Solution Design
  References, checks observed dataLayer events, required fields, types,
  allow-lists, page/selector conditions and optional network observation, and
  reports an alignment score with remediation. `--fail-on-sdr-mismatch` provides
  a CI gate. Parameter values and query strings are not serialized.

### Fixed
- A PyTagShield-contract response with HTTP 202 and body status `rejected` is no
  longer reported as forwarded; unknown statuses fail closed and `backpressure`
  is treated as transient. Covered by local HTTP contract tests.
- Events without a subject no longer share the `_anonymous` PyTagShield
  identifier; each uses a stable event-scoped `anon:<event_id>` fallback.
- Updated `Cargo.lock` for RUSTSEC-2026-0381/0382/0383
  (`rustls-webpki` 0.103.16, `webpki-roots` 1.0.10,
  `webpki-root-certs` 1.0.10).

## [0.6.0] - 2026-10-22

### Added
- GTM container JSON/YAML inspection with findings, best-effort draft
  import/export and the `gtm` CLI; imports never activate a container.
- Self-hosted control plane for containers, revisions, environments,
  publication/rollback, revision diffs, audit sequence and secret references,
  plus conservative PyTagShield configuration export.
- Shared event contract v1, secret-free published configuration with SHA-256
  integrity, filesystem CDN publication, a collection endpoint with in-memory
  or durable SQLite deduplication, and optional PyTagShield forwarding.
- Web, iOS and Android SDKs with strict validation, consent-aware queues,
  batching/retry, auto-flush, bounded local storage and sanitized debug
  snapshots.
- Collection deployment examples, Android/Web/iOS CI jobs and GTM-focused
  getting-started documentation.
- `pytagmanager lighthouse-ci`: repeated Lighthouse runs aggregated by median
  with observed ranges, failed-run retention, explicit budgets, confidence and
  limitations. A single run is no longer presented as a performance verdict.
- `pytagmanager cmp audit`: evidence-backed CMP detection (Cookiebot, OneTrust,
  Usercentrics, Didomi, Quantcast, TrustArc, Osano, Google Funding Choices),
  Cookiebot/Google Consent Mode state, pre/post-choice request ordering, reload
  persistence checks, stable findings and a v1 JSON schema. Read-only by
  default; consent interaction requires explicit authorization. Reports never
  include raw cookie values or request query strings.
- CMP audit now reads documented IAB TCF v2 purpose consents and GPP metadata,
  normalizing them without serializing TC/GPP strings or parsed GPP section
  payloads, and accepts data-only custom adapter files for unsupported CMPs.
- CMP audit now reads OneTrust's documented `OnetrustActiveGroups` list. Group
  IDs are retained as vendor state and are not mapped to normalized categories.
- Collection batches now consume one rate-limit token per event instead of one
  per request. Trusted-proxy CIDRs can opt in to `X-Forwarded-For` (or a chosen
  header) for rate-limit identity; untrusted peers and malformed headers fall
  back to the direct socket address.

### Fixed
- Base `pytagmanager` CLI imports no longer require the optional `yaml` or
  Playwright diagnostics dependencies.
- Built wheels now bundle the Web SDK asset, so CDN publication works from a
  fresh install instead of depending on an untracked `sdk/web/dist` directory.
- Web SDK retry timer no longer leaves a stale retry deadline that could
  suppress later retries.

## [0.5.0] - 2026-10-19

### Added
- `pytagmanager gtm-plan --generated out.json --container GTM-XXXX --credentials sa.json`
  compares a generated container export with the live GTM container and reports
  added/existing/conflicting tags, triggers, and variables. Read-only; never
  writes to GTM. Exits 1 when conflicts exist. Unit tests cover the planner.

## [0.4.1] - 2026-10-19

### Added
- `diagnose --site-wide --history ... --fail-on-regression`: exits `1` when
  the previous run's site/template health score dropped by the configured
  threshold, so scheduled CI jobs can fail without parsing the report.

## [0.4.0] - 2026-10-19

### Added
- Data Dictionary GTM cross-referencing (`--gtm-config` / `--gtm-container`
  with `--gtm-credentials`): maps each observed dataLayer field to the GTM
  tags, triggers, and variables that consume it (via Data Layer Variables),
  and adds a GTM blast-radius section to `--compare-to` drift reports.
  Matching is exact/dot-suffix only; no speculative field-to-tag claims.

## [0.3.5] - 2026-10-18

### Added
- Interactive standalone HTML/SVG rendering of the Tag Execution Graph (`build_graph_html`), plus a `--tag-graph-html PATH` option on `diagnose` that writes it. The file embeds the graph JSON (safely escaped) and needs no server or external assets: one column per node kind, edges dashed by evidence strength, hover tooltips, and click-to-highlight of a node's neighbourhood (RECHECK-052).

## [0.3.4] - 2026-10-18

### Added
- Runnable TypeScript Playwright export (`export_playwright_ts_script`), alongside the Python draft, and a `playwright_ts_draft` field in the JSON report. The Python draft stays deliberately non-runnable (`raise NotImplementedError`); the TypeScript spec is a valid spec a Playwright runner will execute, but calls `test.fixme(...)` unconditionally so an unreviewed draft is reported as pending, never passed (RECHECK-051).

## [0.3.3] - 2026-10-18

### Changed
- Depend on MudFish's Rust crates via the release tag `rust-v0.1.3` instead of
  the raw commit `71176fa`, so crawler-framework upgrades are deliberate and
  revertible (part of the cross-repo MudFish pilot).
- Migrated to MudFish's `BrowserRenderer::launch(chrome_path: Option<&Path>)`
  signature (`launch(None)`, i.e. host Chrome) introduced in `rust-v0.1.3`.
- Aligned `Cargo.toml` version with `pyproject.toml`/`__version__`.

## [0.3.2] - 2026-10-17

### Fixed
- Audit remediation: security hardening, correctness fixes, and lint/CI gates.

## [0.3.1] - 2026-10-12

### Fixed

- **The Phase 1.8 interactive-element objectives had no canonical event
  mapping, so seven of the fourteen objectives the heuristics engine can
  emit silently fell through to the generic fallback in every exporter.**
  `recommend/heuristics.py` can produce `Cart Modification`, `Wishlist
  Intent`, `Content Discovery`, `Pagination`, `Video Engagement`,
  `Navigation`, and `Modal Interaction`, but `export/_taxonomy.py`'s
  `CANONICAL_EVENT_MAP` only covered the original seven, so those
  recommendations exported as the platform-neutral `custom_event` (and,
  in GA4/Segment/RudderStack, as their generic default event name). Added
  real, platform-neutral canonical keys (`remove_from_cart`,
  `add_to_wishlist`, `content_discovery`, `pagination`,
  `video_engagement`, `navigation`, `modal_interaction`) plus matching
  spec entries in `ga4.py` (using GA4's documented `remove_from_cart` /
  `add_to_wishlist` / `video_start` recommended events where they exist),
  `segment.py`, and `rudderstack.py` (e.g. Segment's Ecommerce v2 spec
  name `Product Removed`). `intent/ollama_classifier.py`'s `_TAXONOMY`,
  despite a comment claiming it "matches recommend/heuristics.py's
  taxonomy," was also missing these seven — so the LLM classification
  path could never emit them either; it now matches. New tests in
  `tests/python/test_exporters.py` assert every heuristic objective has a
  non-fallback canonical event, every canonical event has a spec entry in
  all three name-mapping exporters, and the Ollama taxonomy equals the
  heuristic taxonomy exactly.

## [0.3.0] - 2026-10-04

### Changed

- Crawl engine now runs on MudFish (`mudfish-core`/`mudfish-frontier`/
  `mudfish-fetch`/`mudfish-browser`, git dependencies on
  `github.com/Mullassery/MudFish`) instead of this crate's own
  fetcher/frontier/robots implementation, which has been deleted
  (`src/crawler/{fetcher,frontier,robots}.rs`). `Page` gained
  `crawl_status`, `rendered`, `network_requests`, and `cookies` fields.
  New `crawl_site(..., browser_mode="off"|"auto"|"always")` /
  `pytagmanager crawl --browser {off,auto,always}` option (default `off`,
  no behavior change) for lightweight per-page browser rendering via
  MudFish's real headless-Chrome engine. See `docs/internal/ROADMAP_HONEST.md` for the
  disclosed limitations (notably: the browser-render path doesn't go
  through MudFish's SSRF guard yet).

## [0.2.2] - 2026-09-27

### Fixed

- `src/crawler/frontier.rs`: `Frontier::has_capacity()` no longer also checks
  `seen.len() < max_pages` -- that extra check caused the BFS loop to exit as
  soon as `seen` (URLs *discovered*, not fetched) reached `max_pages`, even
  while already-accepted URLs were still sitting unfetched in the queue.
  Concretely, `crawl(url, max_pages=1)` returned zero pages instead of the
  seed page it should always return. See `docs/internal/ROADMAP_HONEST.md` for full
  verification detail and the regression tests added.

## [0.2.1] - 2026-09-22

Everything shipped on `main` since the v0.2.0 version bump (2026-08-31),
published to PyPI as v0.2.1 on 2026-09-22 — see `docs/internal/ROADMAP_HONEST.md`'s CI/CD
section for the current PyPI status. Highlights, in shipped order:

- Tracking Observability & Diagnostics: Runtime State Capture (cookies/
  storage/dataLayer snapshots + diffing), Website Data Dictionary (schema
  drift, presence-vs-availability labeling, purpose classification),
  broadened browser-behavior intelligence (scroll-depth interactions,
  cross-implementation consistency checks, Runtime Event Map, formalized
  Interaction Trace).
- GTM Client/Server Execution Intelligence & Tag Execution Graph:
  static tag/vendor scanning (`scan-tags`), duplicate/conflicting
  implementation detection, hedged server-side tagging indicators, and
  the unified Tag Execution Graph (`diagnose --tag-graph`).
- Playwright Discovery & Test Intelligence: evidence-backed Test
  Candidates generated from diagnosis/consistency/regression findings,
  with Playwright draft-script export.
- Automated Script Impact & Web Performance Intelligence
  (`pytagmanager perf`): real browser-native performance measurement,
  script inventory + dependency graph, controlled isolation experiments,
  tagging-vs-performance join, CPU throttling, and history/regression
  tracking.
- Client-rendered crawling (`crawl --render`): rendered-DOM discovery,
  per-page screenshot capture, analytics sniffing, and bounded
  interaction simulation for sites whose content only exists after JS
  runs.
- `OllamaIntentClassifier` wired directly into `crawl --intent ollama`
  and the public `pytagmanager` API (previously implemented but not
  reachable from the CLI).
- `Cargo.toml` version drift fix (was stuck at 0.1.3 while
  `pyproject.toml`/`__init__.py` had already moved to 0.2.0).
- CI fix: `ci.yml` now installs the `pytagmanager[diagnostics]` extra and
  a Playwright Chromium binary before running `pytest` — previously every
  push since Tracking Observability landed failed pytest's collection
  phase outright (`ModuleNotFoundError: No module named 'yaml'`).

### Fixed

- `src/lib.rs`: the `crawl()` pyfunction no longer panics (via PyO3's
  panic-to-`PanicException` conversion) if `tokio::runtime::Runtime::new()`
  fails — the failure now propagates as a catchable Python `RuntimeError`
  through a new `AppError::Internal` variant.
- `src/crawler/fetcher.rs`: `Fetcher::build()` no longer panics if
  `reqwest::Client::builder().build()` fails — propagated through the
  `Result<Self, AppError>` the function already returns, same as its other
  failure modes.
- `src/crawler/orchestrator.rs`: corrected a stale doc comment on
  `crawl_with_fetcher` claiming the real entry point calls `Fetcher::new()`
  — it actually calls `Fetcher::build(true, ...)` directly.

See `docs/internal/ROADMAP_HONEST.md` for exactly which sub-items of the above are
fully shipped vs. disclosed-partial, and for known bugs/tech debt, plus
the now-verified (and currently red) `dependency-audit` CI job results.

## [0.2.0] — version bumped in repo 2026-08-31, published to PyPI 2026-09-14

No git tag exists for this release in this repository as of this writing.

- Relicensed the project from a proprietary license to Apache-2.0.
- Added Tracking Observability & Diagnostics (real-browser interaction →
  dataLayer → GTM → GA4 correlation, rule-based root-cause diagnosis) and
  Site-Wide Tagging QA (cross-page template consistency, health scoring).
- **PyPI platform coverage note**: this release published only a macOS
  arm64 wheel + sdist (no Docker/zig available locally for manylinux
  cross-compilation at publish time), narrower than v0.1.3's release
  (macOS x86_64 + arm64 + Linux x86_64 + aarch64 + sdist). See
  `docs/internal/ROADMAP_HONEST.md` for detail.

## [0.1.3] — 2026-08-26

- Added non-GTM exporters (GA4, Segment, Snowplow, Tealium, RudderStack,
  Adobe Tags).
- Added crawl-to-crawl diffing (`pytagmanager diff`).
- Added `OllamaIntentClassifier` (local-LLM business-intent
  classification via Ollama).
- Published a proprietary LICENSE for the initial public release (later
  superseded by the Apache-2.0 relicense in 0.2.0).
- CI fix: create and activate a virtualenv before `maturin develop`.
- Added README metadata + `abi3-py39` PyO3 feature for broader wheel
  compatibility.

## [0.1.1] — 2026-08-12

- Added an SSRF guard to the Rust crawler (blocks loopback and cloud
  metadata-service addresses).
- Added the Rust/Python integration test suite and initial CI workflow.

## [0.1.0] — initial commit

- Rust crawler (BFS, sitemap.xml, robots.txt) + semantic DOM graph engine
  (selectors, ARIA).
- Rule-based tracking recommendation engine.
- CLI (`pytagmanager crawl`) + GTM export.
- Initial product vision and roadmap documents.
