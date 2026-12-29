<p align="center">
  <img src="docs/assets/pytagmanager-banner.svg" alt="PyTagManager — find out why a tag didn't fire and what to fix" width="100%" />
</p>

# PyTagManager

**Find out why a tag didn't fire — and what to fix — without stepping through GTM Preview one interaction at a time.**

PyTagManager is an open-source debugging and implementation-intelligence toolkit for Google Tag Manager. It reads your GTM container, drives the real site in a real browser, and correlates the full chain:

```
interaction → DOM mutation → dataLayer → GTM → analytics request → destination
```

When something breaks, you get a specific finding with evidence, a confidence level, and a remediation hint — not a raw event log to interpret by hand.

<!-- badges:start -->
[![PyPI Version](https://img.shields.io/pypi/v/pytagmanager?logo=pypi&logoColor=white)](https://pypi.org/project/pytagmanager/)
[![PyPI Downloads](https://img.shields.io/pypi/dm/pytagmanager?label=downloads%2Fmonth&logo=pypi&logoColor=white)](https://pypistats.org/packages/pytagmanager)
[![Python Versions](https://img.shields.io/badge/python-3.10%2B-blue?logo=python&logoColor=white)](https://pypi.org/project/pytagmanager/)
[![License](https://img.shields.io/github/license/Mullassery/PyTagManager)](https://github.com/Mullassery/PyTagManager/blob/main/LICENSE)

[![CI](https://github.com/Mullassery/PyTagManager/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Mullassery/PyTagManager/actions/workflows/ci.yml)

[![GitHub Stars](https://img.shields.io/github/stars/Mullassery/PyTagManager?style=social)](https://github.com/Mullassery/PyTagManager/stargazers)
[![GitHub Forks](https://img.shields.io/github/forks/Mullassery/PyTagManager?style=social)](https://github.com/Mullassery/PyTagManager/forks)
[![Last Commit](https://img.shields.io/github/last-commit/Mullassery/PyTagManager)](https://github.com/Mullassery/PyTagManager/commits/main)
[![Open Issues](https://img.shields.io/github/issues/Mullassery/PyTagManager)](https://github.com/Mullassery/PyTagManager/issues)
<!-- badges:end -->

> **Status:** v0.6.1, actively developed and solo-maintained. The PyPI wheel is macOS arm64 only; other platforms build from source and need a Rust toolchain. The published test suite is 23 Rust tests + 737 Python tests, including real headless-Chromium runs. See [Limitations](#limitations) before relying on it in production.

## Why this exists

GTM Preview tells you what fired. It does not tell you:

- which tags **should** have fired but didn't;
- which trigger condition or variable reference is the reason;
- whether the same business action fires the **same event shape** on every template;
- whether a tag is duplicated, blocked by consent, or lost between dataLayer and the network;
- whether required SDR events and fields appear with the right names, types and firing conditions;
- how much a script actually costs when you block it and re-measure.

Engineers answer those questions today by hand-inspecting pages, clicking through Preview one journey at a time, and discovering regressions after reports look wrong. PyTagManager automates that loop and keeps the evidence attached.

**It is not a GTM replacement, a CDP, or an attribution/measurement platform.** GTM remains the tag manager. PyTagManager observes, explains, and proposes reviewable changes; it never activates anything in production on its own.

## What is tested

**Well**: automated tests run the real code, including failures, against the real database or service it needs. **Partly**: only some paths are tested, or a local stand-in replaces the outside service. **No**: no automated test runs it. Try anything not marked **Well** with your own setup before you rely on it.

| Area | Tested | How | Not tested |
|---|---|---|---|
| Reviewing a GTM container, plans, dictionary | **Well** | Python tests with sample containers | Every kind of tag |
| Diagnosis, tag scan, consent check | **Well** | A real Chromium on local test pages | Your site, and other browsers |
| Performance experiments, Lighthouse | **Partly** | Real Chromium, and saved Lighthouse results | Real visitors |
| Collecting events | **Partly** | Python tests over HTTP | Heavy use |
| Google Tag Manager and GA4 | **Partly** | Stand-ins | Real accounts |
| Web SDK | **Partly** | 11 tests with a simulated browser | Real browsers |
| iOS and Android SDKs | **Partly** | iOS: 19 checks on a Mac. Android: built in CI | Real phones |
| Page types by a local model | **Partly** | The fixed rules | The tests need one specific Ollama model |

Last checked: 2026-12-23.

## Install

Requires Python 3.10+.

```bash
pip install pytagmanager

# Browser diagnostics, dictionary, perf, and CMP audit extras:
pip install 'pytagmanager[diagnostics]'
playwright install chromium
```

The published wheel is macOS arm64. Linux/Windows currently install from the sdist and need a Rust toolchain. Full setup notes: [`docs/GETTING_STARTED.md`](docs/GETTING_STARTED.md).

## 60-second tour

No GTM credentials required for any of these.

```bash
# 1. Explain likely faults in an exported GTM container.
pytagmanager gtm inspect gtm-container.json

# 2. Crawl a site, build a semantic DOM graph, and recommend tracking.
pytagmanager crawl https://example.com --max-pages 20

# 3. Drive a real browser and diagnose the runtime chain.
pytagmanager diagnose https://example.com --max-pages 10
```

### Go deeper

```bash
# Does the event survive from dataLayer to the network?
pytagmanager diagnose https://example.com --trace --format json

# Is the same business action implemented consistently site-wide?
pytagmanager diagnose https://example.com --site-wide --max-pages 100

# Does the live implementation match the uploaded Solution Design Reference?
pytagmanager diagnose https://example.com --scenario checkout.yml --sdr sdr.json --format json

# What variables exist, what type are they, and what changed since last week?
pytagmanager dictionary https://example.com --compare-to baseline.json

# What would change in the live container before I publish anything?
pytagmanager gtm-plan --generated gtm.json --container GTM-XXXXXXX --credentials sa.json
```

## Use cases

- **A tag stopped firing after a release.** Run `diagnose --site-wide --history health.json` and compare the failing template against the previous run.
- **You are migrating or auditing GTM.** Inspect the export with `gtm inspect`, crawl the site with `crawl --export gtm`, and review the delta with `gtm-plan` before touching production.
- **You need to prove consent actually blocks tracking.** Use `cmp audit` to capture pre/post-choice requests and reload persistence without making a compliance claim.
- **A vendor script looks expensive.** Use `perf --isolate` to block it plus its downstream dependencies and re-measure the same page.
- **A tracking bug needs a regression test.** Turn findings into `--test-candidates`, review them, then formalize the useful ones as Playwright tests.
- **The implementation drifted from the analytics spec.** Run `diagnose --sdr sdr.json --fail-on-sdr-mismatch` in CI and fail on missing events, fields, types or firing conditions.
- **You audit the same site every night or after every release.** Add `--snapshot-store ./audits`: unchanged pages are revalidated instead of downloaded, and `diff --snapshot-store` says whether a missing page is gone, blocked, redirected or just not reached. See [Repeat audits](#repeat-audits-snapshots-and-tracking-data-checks).
- **The dataLayer sends the wrong price or SKU.** Run `crawl --render --data-check-model ...` to compare what each page shows with what its dataLayer sends (optional, uses QuillSift).

## What it does

| Area | Commands | Question it answers |
|---|---|---|
| **GTM config review** | `gtm inspect`, `gtm-plan`, `gtm import/export` | Which tag, trigger, or variable is misconfigured — before runtime? |
| **Runtime diagnosis** | `diagnose`, `--scenario`, `--site-wide`, `--history` | What fired, what should have fired, where did they diverge, and why? |
| **SDR validation** | `diagnose --sdr`, `--fail-on-sdr-mismatch` | Does the live implementation match the required events, fields, types and conditions? |
| **Data dictionary** | `dictionary` | Which dataLayer fields, cookies, and storage keys exist, where, and how did they drift? |
| **Tag execution** | `scan-tags`, `--tag-graph`, `--detect-duplicate-tags`, `--detect-server-side-tagging` | Which vendors are present, what is duplicated, and what is inferred vs. observed? |
| **Performance** | `perf`, `lighthouse`, `lighthouse-ci` | What do LCP/TBT/INP look like, and what happens when one script is blocked? |
| **Consent** | `cmp audit`, `cmp tags` | What does the CMP expose, what fired before/after choice, does it persist, and did any tag fire against the recorded consent? |
| **Implementation** | `crawl --export`, `diff`, `--render` | What should be tagged, and what changed between crawls? |
| **Operations** | `container`, `config`, `environment`, `cdn`, `serve-ingest` | How is tag configuration versioned, reviewed, published, and collected? |
| **Ecosystem contract** | `squid-crm manifest`, `squid-crm findings` | What exact Squid-CRM custom-object schema and write plan should consume PyTagManager findings? |

### GTM container analysis

`gtm inspect` works on an exported JSON/YAML container and reports deterministic findings across triggering (missing/dangling/self-blocking triggers, blank or space-padded Custom Event names, broken or RE2-unsupported regex, expired schedules, broken tag sequencing), variables (undefined or misspelled references with a "did you mean" hint, built-ins that are not enabled, bracket-syntax dataLayer paths, Data Layer v1, invalid Custom JS, lookup tables without a default), GA4 data quality (invalid/reserved/capitalised event and parameter names, missing ecommerce fields, duplicate `page_view`, malformed or `UA-` Measurement IDs), duplication, Custom HTML (missing `<script>`, hard-coded gtag, nested containers, `document.write`) and consent/privacy (pixels without a consent requirement, tracking on Consent Initialization, likely PII sent to GA4). Every finding says what is wrong, why it matters, and how to fix it; `--fail-on high` makes it a CI gate. See [`docs/GTM_AUDIT.md`](docs/GTM_AUDIT.md).

`gtm-plan` compares a generated container against the **live** container and reports what would be added, already exists, or conflicts. It is read-only. `gtm import` creates a draft revision and never activates it; unsupported trigger conditions and variable types are reported instead of silently reinterpreted.

### Runtime diagnosis

`diagnose` injects an observer before page scripts run, captures clicks/submits/changes, SPA navigation, JS errors, consent state, `fetch`/XHR calls, and runtime storage/dataLayer snapshots. It then groups the stream into one journey per interaction and runs deterministic rules for:

- missing or misnamed dataLayer events;
- tags that did not execute;
- missing or unconfirmed GA4 requests;
- duplicate events;
- consent-blocked tracking;
- JS errors immediately preceding a missing event;
- SPA navigation without a page view;
- parameter loss between dataLayer and the network request;
- missing ecommerce parameters;
- content-pattern PII leaks.

Every finding carries **severity** (how bad) and **confidence** (how sure the rule is why): `Confirmed`, `Highly likely`, `Possible`, or `Needs investigation`. A JS-error correlation is never presented with the same certainty as a directly observed missing event.

`--sdr` validates the observed journeys against a JSON/CSV Solution Design Reference: event presence, required parameters, types, allow-lists, page/selector conditions, duplicate firing, and optional network observation. It reports an alignment score, per-event failures and remediation hints; `--fail-on-sdr-mismatch` turns any failed check into exit code 1 for CI. See [`docs/SDR_VALIDATION.md`](docs/SDR_VALIDATION.md).

`--site-wide` clusters pages into templates, surfaces cross-page regressions like “51 of 342 product pages never send `add_to_cart`”, flags statistical outliers, checks the same business action across implementations, and builds a runtime event map. `--history` plus `--alert-webhook` turns repeated runs into a regression signal for cron/CI.

### Tag Execution Graph and Test Candidates

`scan-tags` detects GTM containers, including ones served from your own domain or inside iframes, and 55 other technologies (GA4, Google Ads, Meta Pixel, Adobe, Segment, Matomo, Piano, Tealium, Hotjar, and others). It reads the page, a second DOM snapshot for late scripts, and the network traffic, and reports account IDs, evidence and confidence. Add your own vendors with `pytagmanager --providers FILE`. See [`docs/PROVIDERS.md`](docs/PROVIDERS.md).

`--tag-graph` joins static scan nodes, interaction traces, duplicate findings, and server-side indicators into one graph. Every edge is labeled with an evidence level (`Observed`, `Inferred`, `Suspected`, `Unknown`, or `Not observed`) — never stronger than the underlying evidence. The graph can be exported as a standalone interactive HTML/SVG file.

`--test-candidates` turns findings into reviewed-before-use Playwright candidates. Severity is structurally capped at “Requires verification”; generated drafts end in `raise NotImplementedError` so they cannot be mistaken for passing tests.

### Performance with controlled experiments

`perf` measures real browser-native LCP, CLS, FCP, TBT, and INP over repeated runs (median, not a single sample), builds a script inventory with initiator and dependency data, and supports real CDP CPU throttling.

The differentiator is isolation: block one script — or a class such as `ads`/`analytics`/`tag_management` — plus everything downstream of it, and re-measure. Results are reported as **observed impact for that experiment**, never as a universal claim about a script's cost.

`lighthouse-ci` runs independent audits, keeps failures instead of dropping them, reports medians/ranges, and only fails against explicit budgets you provide.

### One audit across the family: URLs, content, browser tags, server-side tags, performance

```
MudFish  ->  QuillSift  ->  PyTagManager     ->  PyTagShield           (+ Lighthouse CI)
URLs         content        browser tagging      server-side tagging      performance
```

```bash
pytagmanager site-audit https://shop.example --max-pages 10 \
  --snapshot-store ./audits \                    # MudFish: page history; reruns revalidate
  --web-container web.json --server-tags server-tags.json \   # PyTagShield: pytagshield-server --manifest --sgtm server.json
  --data-check-model llama3.1 --data-check-cache ./checks \   # QuillSift (optional)
  --lighthouse-runs 3 --lighthouse-budget lcp_ms=2500 \      # Lighthouse CI (optional)
  --previous last.json --json-out today.json --markdown-out today.md --fail-on high
```

Its purpose is to put clear tagging issues in front of the people who fix them. The report
opens with an **overview** (what is possible on these pages, what is done, what is not done
correctly), then **since the last audit** (fixed, still open, new, reopened), then the
**tagging issues** in four groups:

| Group | Examples |
| --- | --- |
| Missing tags | Pages or funnel steps that send nothing, a product page without `view_item`, a confirmation page without `purchase`, a tag that fires at desktop but not mobile, clicks or regions (header, menu, footer) with no tracking, tags that stopped since the last audit |
| Too many tags | Several GA4 measurement ids on a page, a GTM container loaded twice, `page_view` sent twice, Universal Analytics code still sending, test events in production, unapproved vendors |
| Conflicting tags | The browser and server-side GTM sending the same GA4 id, gtag.js and GTM configuring one id, the client or session id changing between product and checkout, the payment provider as the thank-you page's referrer, shown and tracked prices disagreeing |
| Tag present but not configured | A purchase without value, currency or items, a value read before it was set, `undefined` values, GA4 naming limits, fragile CSS / text / div triggers, ecommerce data scraped from the page, outliers that inflate engagement or revenue |

Security (passive: no attack traffic), SEO (QuillSift's content parse), URLs (pages and
subdomains the sitemap does not list) and performance (Lighthouse CI) follow as other findings.

Useful options: `--viewport desktop --viewport mobile` (compare viewports), `--click` (click a
sample of elements per page region), `--order-url` (a test order's thank-you page),
`--funnel-add-to-cart`, `--funnel-step NAME=URL`, `--approved-vendors FILE`,
`--sgtm-container server.json` (with PyTagShield: overlap and container lint).

How each piece of evidence is gathered, and how the report is laid out:
[docs/SITE_AUDIT.md](docs/SITE_AUDIT.md).

### Repeat audits: snapshots and tracking-data checks

Most tracking work means crawling the same pages again and again: after every release, every container publish, every night. Two opt-in additions make that cheaper and more informative. Neither changes anything unless you ask for it.

```bash
# Record each audit in a snapshot store. Repeat audits ask the server whether
# each stored page changed; unchanged pages come back as 304 and are not downloaded again.
pytagmanager crawl https://shop.test --snapshot-store ./audits --save-snapshot today.json

# What happened to each page between the last two audits: now 404, blocked by
# robots.txt, redirected, no longer linked, or simply not reached because an audit was capped.
pytagmanager diff last-week.json today.json --snapshot-store ./audits

# Do the values the dataLayer sends match what the page shows? (needs pytagmanager[quillsift])
pytagmanager crawl https://shop.test --render --data-check-model llama3.1 \
  --data-check-cache ./checks          # local Ollama by default; only changed pages reach the model
```

- **Snapshot store**: the [MudFish](https://github.com/Mullassery/MudFish) snapshot format. Every page reached is recorded, including robots-blocked and failed ones, with content hashes and the stored body. `page.revalidated` marks pages answered with a 304, and `page.content_sha256` identifies identical analysis input across audits. Because it's a standard store, `mudfish diff --store ./audits` and QuillSift's `extract_changed` read it directly.
- **Renders are never reused.** Tags fire from scripts loaded from elsewhere, such as the GTM container, and those can change while the page doesn't. Rendered pages are always rendered again.
- **Tracking-data accuracy** (`pytagmanager.datacheck`):
  - [QuillSift](https://github.com/Mullassery/QuillSift) reads the values a visitor sees, using a schema-validated LLM extraction.
  - They are compared with the latest dataLayer push. GA4 ecommerce fields are the default: value, currency, item ID, name and price. Custom fields can be checked too.
  - Each field is reported as `match`, `mismatch` (with both values), `not_on_page` or `not_tracked`.
  - The page's visible text goes to the model you choose; the CLI defaults to a local Ollama.

#### Why crawl the same pages repeatedly

| Situation | What repeat audits give you |
| --- | --- |
| **Nightly or weekly tag health monitoring** | Each audit downloads only pages that changed, so a daily audit of thousands of URLs costs far less bandwidth, time and load on the site (and is less likely to trip a WAF). The diff lists only what changed. |
| **Before and after a release or container publish** | Audit, deploy, audit again, then diff the two runs. "The checkout tag is missing" is told apart from "the checkout page now returns 404", "is blocked", or "redirects to a new URL". |
| **Site migration or replatforming** | Redirected, removed and unlinked pages are named per URL, so tracking gaps from the move aren't confused with broken tags. |
| **Ecommerce data accuracy** | Prices, SKUs and currencies change daily. Run the data check on every audit with `--data-check-cache`: only pages whose text changed reach the model, and a dataLayer that still sends yesterday's price shows up as a `mismatch`. |
| **Consent and CMP rollouts** | Re-audit the same templates as a CMP rolls out region by region. The store keeps every run, so each change in what a template does can be traced to the audit where it appeared. |
| **"When did tracking break?"** | The store keeps every run, with its outcome and content hash per URL, so you can find the first audit where a page changed. |
| **Agencies auditing many client sites on a schedule** | Conditional requests keep repeat audits polite. A capped audit is recorded as truncated, so missing pages read as "not reached", not "removed". |
| **Erasure requests** | `mudfish snapshot --store ./audits purge URL` removes a page's stored content, and QuillSift's next `extract_changed` deletes what it extracted from that page. |

### Consent evidence, not compliance scores

`cmp audit` detects CMP signatures, reads documented consent state, records pre/post-choice analytics and advertising requests, and checks reload persistence. Cookiebot categories are normalized; Didomi purpose/vendor IDs and OneTrust active group IDs are retained as vendor state without inventing a category mapping. It normalizes documented TCF v2 and GPP signals without serializing raw TC/GPP strings, and supports data-only custom adapters.

It is read-only by default. It never treats a banner as proof of enforcement, never produces a compliance verdict, and only clicks a consent choice when you pass both `--consent-action` and `--authorize-consent-interaction` in an environment you control.

#### Tags against a consent record

Give `cmp audit` the `consent.v1` record your CMP holds for the session you are testing (the stack's shared consent contract, from pyconsent), and every observed request is checked against it per purpose and vendor:

```bash
pytagmanager cmp audit https://shop.test/ --consent-record persona-denied-ads.json --tag-map tags.json
pytagmanager cmp tags saved-audit.json --consent-record persona-denied-ads.json   # re-check a saved JSON report; exits 1 on a high finding
```

Requests are attributed to a vendor and purpose by built-in endpoint rules (Google, Meta, TikTok, LinkedIn, Microsoft, Hotjar, Segment and others), or by your own declarations in `tags.json`: `{"tags": [{"tag": "ga4", "vendor": "google", "purposes": ["analytics"], "hosts": ["google-analytics.com"]}]}`.

| Finding | When |
| --- | --- |
| `consent.tag_fired_against_consent` (high) | The record denies the purpose or the vendor, or is withdrawn |
| `consent.tag_fired_without_known_consent` (medium) | The record does not cover the purpose or vendor, or is expired or invalidated. Unknown consent is not permission |
| `consent.tag_fired_without_record` (info) | Consent-based tags fired and no record was given |
| `consent.tag_purpose_mismatch` (medium) | A declared tag reached an endpoint that serves an undeclared purpose |
| `consent.tag_unmapped` (info) | A tracking request no rule or declaration covers |

`essential` and `transactional` purposes are not checked against the record. PyTagManager only observes: blocking is PyTagShield's job. Findings never include the record's subject id.

## Evidence, not confident guesses

This project has an explicit documentation-honesty policy:

- **Confidence is part of the output.** Findings distinguish directly observed facts from correlations, inferences, and possibilities.
- **Server-side tagging is hedged by construction.** A browser can only infer relaying from request shape; indicators are always `Likely` or `Possible`, never `Confirmed`.
- **No fabricated metrics.** Missing Lighthouse/Chrome binaries raise an error instead of inventing scores. Per-script CPU time and long-task attribution are disclosed as not measured rather than estimated.
- **SDR reports do not leak parameter values.** They contain presence, type and allow-list outcomes; raw dataLayer values and URL query strings are omitted.
- **Writes are reviewable.** GTM import creates drafts, `gtm-plan` is read-only, and publishing still requires explicit human action.
- **Local-first.** Telemetry does not leave your machine. Optional LLM classification runs against a local Ollama model and falls back to deterministic heuristics when it is unavailable.

See [`docs/internal/ROADMAP_HONEST.md`](docs/internal/ROADMAP_HONEST.md) for exactly what is built and reachable, built but not reachable, not built, and red in CI.

For the PyTagManager-owned Squid-CRM findings contract, run `pytagmanager squid-crm manifest` and see [`docs/SQUID_CRM_FINDINGS.md`](docs/SQUID_CRM_FINDINGS.md). It is a proposed contract with no live Squid-CRM write path yet.

## What's next

SDR validation v1 now covers observed dataLayer events and parameters. Remaining priority work:

- **SDR depth:** cross-platform network parameter contracts (GA4/Adobe/Segment/etc.) and multi-page/SPA condition joins.
- **Data-layer recommendations:** parameter `available` flags, JSON-LD/microdata prefilling and a Markdown implementation guide.
- **Release integrity:** multi-platform wheel artifacts beyond the macOS arm64 wheel; source installs already use the sdist.
- **Ecosystem contracts:** the PyTagManager side of the Squid-CRM findings contract is defined; Squid-CRM acceptance and a live write test remain pending.

See [`docs/internal/QUEUE_STATUS.md`](docs/internal/QUEUE_STATUS.md) for the prioritized backlog.

## How it fits together

```mermaid
flowchart LR
    GTM[GTM container export] --> INSPECT[gtm inspect / gtm-plan]
    SITE[Website] --> CRAWL[crawl / render]
    CRAWL --> GRAPH[Semantic DOM graph]
    GRAPH --> REC[Tracking recommendations]
    REC --> EXPORT[GTM · GA4 · Segment · Snowplow · Tealium · RudderStack · Adobe]
    SITE --> DIAG[diagnose: real browser]
    SDR[SDR JSON/CSV] --> DIAG
    DIAG --> CORR[DOM → dataLayer → GTM → network]
    CORR --> FIND[Findings + Test Candidates + SDR alignment]
    DIAG --> TAGGRAPH[Tag Execution Graph]
    SITE --> PERF[perf / Lighthouse / CMP audit]
    EXPORT --> REVIEW[Reviewable GTM import]
    INSPECT --> REVIEW
```

- **Rust core** (`src/`, PyO3 + maturin): MudFish-powered async crawl (priority frontier, sitemap, robots, retry/backoff, per-host circuit breaker, SSRF guard) plus a semantic DOM graph with stable selector generation.
- **Python layer** (`python/pytagmanager/`): orchestration, recommendations, exporters, GTM analysis, browser observation, correlation, diagnostics, SDR validation, site-wide aggregation, data dictionary, tag execution, performance experiments, CMP audit, reporting, and the CLI.
- **Control plane:** immutable configuration revisions, containers, environments, CDN publication, and a collection endpoint that validates and deduplicates events without owning destination routing (PyTagShield or another adapter handles policy). Collection batches consume one rate-limit token per event; forwarding headers are trusted only from explicitly configured proxy CIDRs.

## Who it is for

- **Analytics/marketing engineers** who own GTM and get blamed when events disappear.
- **QA and release teams** who need repeatable tracking checks instead of manual Preview sessions.
- **Agencies and consultants** auditing a site before a measurement migration or consent change.

## Limitations

- **Platform coverage:** macOS arm64 wheel only; Linux/Windows build from source. A manylinux wheel needs a proper cross-compile CI toolchain.
- **GTM writes are not automated.** Draft import/export and plan/diff are implemented; publishing still requires manual review in GTM.
- **Server-side detection is inference.** Browser-visible request shape cannot prove server-side relaying.
- **Performance results are experimental.** They describe the controlled run, not every visitor or field data.
- **Mobile SDKs are built but lightly verified.** Web passes 11 Node tests; iOS builds with 19 executable checks (XCTest pending); Android builds with 28 JUnit tests (no device tests).
- **No compliance certification.** CMP findings are evidence, not a legal opinion.
- **SDR validation is limited to observed journeys.** It checks dataLayer presence, fields, types, allow-lists and conditions; it does not prove GA4/Adobe parameter equivalence, server-side delivery or consent enforcement.
- **Collection hardening is partial.** Per-event batch limits and opt-in trusted-proxy identity are covered by local HTTP tests. Live reverse-proxy/CDN behavior, bounded worker concurrency, and multi-host idempotency remain unverified.
- **Squid-CRM integration is a proposed contract only.** PyTagManager emits a `tagManagerFinding` manifest and records, but does not create Squid-CRM metadata, hold Squid-CRM credentials or write records. Squid-CRM must accept the schema and the lookup/upsert sequence before this is an integration.

## Development

```bash
cargo test     # Rust: selectors, robots, sitemap, DOM parsing, crawl integration
pytest -v      # Full Python suite: heuristics, exporters, diagnostics, SDR, CMP, ingest, perf
```

Browser tests require the diagnostics extra and a Chromium install. Contributor workflow and the documentation-honesty policy are in [`CONTRIBUTING.md`](CONTRIBUTING.md); vulnerability reporting and disclosed risk areas are in [`SECURITY.md`](SECURITY.md).

Architecture, design decisions, and the road not taken:

- [`docs/GETTING_STARTED.md`](docs/GETTING_STARTED.md)
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- [`docs/VISION.md`](docs/VISION.md)
- [`docs/ROADMAP.md`](docs/ROADMAP.md)
- [`docs/CMP_AUDIT.md`](docs/CMP_AUDIT.md)
- [`docs/SDR_VALIDATION.md`](docs/SDR_VALIDATION.md)
- [`CHANGELOG.md`](CHANGELOG.md)
- [`ECOSYSTEM_INTEGRATION.md`](ECOSYSTEM_INTEGRATION.md) — verified ecosystem boundaries, security gaps and blockers
- [`docs/SQUID_CRM_FINDINGS.md`](docs/SQUID_CRM_FINDINGS.md) — proposed Squid-CRM custom-object contract for findings

## Ecosystem integration status

PyTagManager stays standalone, but these cross-repo integrations are not green. Treat them as blockers, not supported paths:

| Integration | Status | Blocking gap | Owner |
|---|---|---|---|
| PyCustomerHub + Squid-CRM | **CODE-SIDE RESOLVED** | Envelope mapping, `squid.*` schemas, and edge write-key auth implemented; live cross-service test pending | PyCustomerHub |
| PyReverseETL + Squid-CRM | **CODE-SIDE RESOLVED** | Squid-CRM adapter sends stable `Idempotency-Key` and native person/company payloads; live account test pending | PyReverseETL |
| PyTagShield + Squid-CRM | **CODE-SIDE RESOLVED** | Event-only consent contract (`pytagshield.consent.v1`) and runnable server implemented; live Squid-CRM test pending | PyTagShield |
| ClusterAudienceKit / PyTagManager + Squid-CRM | **PARTIAL** | Both sides now define versioned custom-object schemas/write plans. Squid-CRM metadata acceptance and live write tests remain. | Squid-CRM + PyTagManager |

Evidence, boundaries and next steps: [`ECOSYSTEM_INTEGRATION.md`](ECOSYSTEM_INTEGRATION.md).

## Related projects

Part of the Mullassery open-source family — PyTagManager sits at the tagging/implementation end of the customer-data stack:

- [MudFish](https://github.com/Mullassery/MudFish) — the crawling engine PyTagManager is built on; audits recorded with `--snapshot-store` are standard MudFish snapshot stores (`mudfish diff` reads them)
- [QuillSift](https://github.com/Mullassery/QuillSift) — optional (`pytagmanager[quillsift]`): schema-validated extraction behind the tracking-data check; its `extract_changed` and `diff_extractions` also read PyTagManager's audit stores
- [PyTagShield](../PyTagShield) — audits server-side tagging (the server-side GTM container) the way PyTagManager audits the web container; the two run the same browser/server overlap rules (`pytagmanager.client_tags.v1` / `pytagshield.destinations.v1`). Neither replaces GTM. It can also consume PyTagManager's managed revisions as startup config. The ingest forwarder sends each event's UUID `event_id` and `x-correlation-id`; PyTagShield keeps both and passes them on to PyCustomerHub, and a PyTagShield `unrouted` status (no route matched) is surfaced as not forwarded
- [OmniPilot](https://github.com/Mullassery/OmniPilot) — optional: drives the same journeys in the Android and iOS apps and proves the on-screen result; app tag evidence comes from the app's analytics debug output or the server side
- [ClusterAudienceKit](../ClusterAudienceKit) — customer segmentation and audience intelligence
- [PyReverseETL](../PyReverseETL) — quality-validated reverse ETL / data activation
- [PyCustomerHub](../PyCustomerHub) — event-driven customer data and engagement platform
- [StatGuardian](../StatGuardian) — runtime data-quality validation
- [PyDeepMesh](../PyDeepMesh) — dependency-graph and vulnerability intelligence
- [Browse all projects](../Mullassery-profile)

## License

Apache-2.0. See [`LICENSE`](LICENSE).

---

If PyTagManager saves you a Preview session, a star helps other analytics engineers find it.
