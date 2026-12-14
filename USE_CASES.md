# PyTagManager - Use Cases

## Overview

**Find out why a tag didn't fire — and what to fix — without stepping through GTM Preview one interaction at a time.** PyTagManager is an open-source debugging and implementation-intelligence toolkit for Google Tag Manager. It reads your GTM container, drives the real site in a real browser, and correlates the full chain:

## Use Cases

- **A tag stopped firing after a release.** Run `diagnose --site-wide --history health.json` and compare the failing template against the previous run.
- **You are migrating or auditing GTM.** Inspect the export with `gtm inspect`, crawl the site with `crawl --export gtm`, and review the delta with `gtm-plan` before touching production.
- **You need to prove consent actually blocks tracking.** Use `cmp audit` to capture pre/post-choice requests and reload persistence without making a compliance claim.
- **A vendor script looks expensive.** Use `perf --isolate` to block it plus its downstream dependencies and re-measure the same page.
- **A tracking bug needs a regression test.** Turn findings into `--test-candidates`, review them, then formalize the useful ones as Playwright tests.
- **The implementation drifted from the analytics spec.** Run `diagnose --sdr sdr.json --fail-on-sdr-mismatch` in CI and fail on missing events, fields, types or firing conditions.

## Repeated crawling of the same pages

Tracking QA is rarely a one-off: the same URLs are audited after every release, every container publish, and on a schedule. Record audits with `crawl --snapshot-store DIR` (a MudFish snapshot store) and:

- **Scheduled monitoring.** A nightly audit downloads only pages whose content changed; the rest are answered with `304 Not Modified`. Less bandwidth and time, a lighter load on the site, and fewer WAF blocks.
- **Release gates.** Audit before and after a deploy or container publish, then run `diff before.json after.json --snapshot-store DIR`. A page missing from the new audit is labelled `returns 404/410`, `blocked by robots.txt`, `now redirects elsewhere`, `no longer linked`, or `not reached (an audit was capped)`, so you know whether to fix a tag or a route.
- **Migrations.** Redirect and removal states per URL show which tracking gaps came from the move.
- **Price and catalog accuracy.** With `--render --data-check-model MODEL --data-check-cache DIR` (optional, `pytagmanager[quillsift]`), each audit compares the values a page shows with the dataLayer values (price, currency, SKU, name, value). Only pages whose text changed reach the model.
- **Incident timelines.** Every run stays in the store, so "when did this page change?" has an answer per URL.
- **Shared with the rest of the family.** The same store works with `mudfish diff --store DIR` and QuillSift's `extract_changed` / `diff_extractions`, with no export step.

Browser renders are never reused between audits: tags fire from scripts loaded from elsewhere (the GTM container), which can change while the page does not.

## Common Scenarios

- Development and testing with PyTagManager
- Integration into existing workflows
- Exploration and prototyping

