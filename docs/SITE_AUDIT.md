# Site audit: how it works, end to end

`pytagmanager site-audit` audits a site's tagging in one run and writes one
report. This page explains how it gets each piece of evidence, how the pieces
are joined, and how the report presents them. Each step says which tool owns
it and whether it is **built** or **planned**.

```
 1. URLs            2. Content          3. Browser tagging       4. Server-side tagging     5. Report
 MudFish      --->  QuillSift     --->  PyTagManager       --->  PyTagShield         --->   one ranked report
 which pages,       what each page      what fires, how,         what sGTM sends,           what is possible,
 what changed       shows               in what order, with      and whether it             what is done,
                                        which values             duplicates the browser     what is wrong
                                                                                            (+ Lighthouse CI)
```

PyTagManager and PyTagShield are audit tools: they read and explain tagging,
and never replace GTM or server-side GTM. Their purpose is to put clear
tagging issues in front of the people who fix them.

---

## 1. How URLs are accessed (MudFish)

| Step | How | Status |
| --- | --- | --- |
| Crawl | MudFish crawls from the start URL, following links, respecting robots.txt, at `--rate-limit` requests/second. | built |
| Sitemap comparison | The sitemap (robots.txt `Sitemap:` lines, else `/sitemap.xml`, sitemap indexes followed) is read and compared with what the crawl reached. Pages and **subdomains** linked from the site but missing from the sitemap are reported: an audit that starts from the sitemap never sees them. | built |
| History | With `--snapshot-store`, MudFish keeps every page's status and content hash. On a rerun it asks the server whether each page changed (`304`), and reports pages new, removed, redirected, blocked or changed. | built |
| Page choice | Pages are picked in a fixed order (start page, order pages, then by depth and URL), and a rerun audits the previous audit's pages first, so "fixed" and "new" compare the same pages. `--max-pages` caps the count; `--url-list` audits exact pages; `--order-url` adds order and thank-you pages the crawl cannot reach (a test order). | built |
| App screens | OmniPilot drives the same journeys in the Android and iOS apps; tag evidence comes from the app's analytics debug output or the server side. | planned |

## 2. How content is accessed on each page (QuillSift)

| Step | How | Status |
| --- | --- | --- |
| Main content | QuillSift parses the rendered HTML (`parse_html`, deterministic, no model): main content without navigation, sidebars and banners, plus title, description, canonical and language. Used by the SEO checks (thin pages, the same content on several URLs, images without alt). | built |
| Shown values vs tracked values | With `--data-check-model`, QuillSift extracts the price, SKU, currency and quantity a page shows (a model call, cached), and PyTagManager compares them with what the dataLayer sends (`content.value_mismatch`, `content.not_tracked`). Unchanged pages reuse the cached extraction. | built (optional) |
| Privacy policy | PyTagShield, with `pytagshield[web]`, checks that the policy names every vendor a server tag sends to. | built (in PyTagShield) |

Without QuillSift installed, the audit still runs; the content stage and the
content-based SEO checks are reported as skipped, with the reason.

## 3. How tag configuration is looked up in the browser (PyTagManager)

Every audited page is opened in a real browser (Playwright, Chromium), in a
fresh session per page so one page's cookies do not change the next.

| What is recorded | How | Status |
| --- | --- | --- |
| Every tag hit, in order | Network requests to GA4 (`/g/collect`, batched hits split), Meta (`/tr`) and the path each took: straight to the vendor or through a server-side GTM host. | built |
| What the tags read | An init script records every `dataLayer.push` (also after GTM replaces `push`), a replaced dataLayer, cookie writes, `localStorage` / `sessionStorage` writes (keys and lengths only) and URL changes. | built |
| Viewports | `--viewport desktop --viewport mobile` (and `tablet`) renders each page at each size with the device's touch and user agent. | built |
| Elements | Every clickable element: region (header, menu, main, sidebar, footer), above or below the fold, visible, covered by an overlay, in shadow DOM, how it can be targeted (id / data attribute, class or text only, clickable div). Hover on menus, scroll to the bottom. | built |
| Clicks | `--click` clicks a sample per region (CTAs first; never form submits, downloads or logout/delete) and records whether a push or hit followed. | built (opt-in) |
| Tagging methods | From GTM's own pushes (`gtm.click`, `gtm.linkClick`, `gtm.formSubmit`, `gtm.elementVisibility`, `gtm.scrollDepth`, `gtm.timer`, `gtm.historyChange`, ...) and, with `--web-container`, from the container's triggers: page load, dataLayer event, element click (CSS selector, class, id, text, data attribute, div), link click, visibility, form, scroll, timer, history, video. | built |
| Order pages | Cart, checkout and confirmation pages are found by URL and title; a confirmation page is reloaded in the same session to check the purchase is not sent again. | built |
| Conversion flow | Home > listing > product > (add to cart, `--funnel-add-to-cart`) > cart > checkout > confirmation (`--order-url`) in **one** session: events per step, client and session ids, item ids, currency, cross-domain linker, payment-provider referrer. | built |
| Consent | Each page again with Global Privacy Control on and no choice made: advertising requests, Consent Mode state. The full CMP audit (accept / reject flows) is the separate `cmp` command. | built |
| Security (passive) | Forms that put sensitive fields in the URL, personal data in hits, insecure or cross-site form targets, CORS on the site's own APIs, missing CSP / frame / HSTS headers, cookie flags, mixed content. No attack traffic is sent; an injection test is out of scope. | built |
| Performance | Lighthouse CI, repeated runs with medians and budgets, rerun on every audit and compared with the previous one. | built (optional) |

## 4. How server-side tag configuration is looked up (PyTagShield)

| Step | How | Status |
| --- | --- | --- |
| Server container | `pytagshield-server --manifest --sgtm server.json` reads a server-side GTM export: each server tag's GA4 ids and Meta pixels, and the events its triggers accept. Credentials and endpoint URLs are left out. | built |
| Joined check | PyTagManager reads that manifest (`--server-tags`) or the export itself (`--sgtm-container`, with PyTagShield installed) and compares it with what the browser actually sent, using the same rules and test vectors as PyTagShield: the browser and the server sending the same GA4 id (`overlap.double_count`), Meta pixel and Conversions API without a shared event id, browser-only tags that ad blockers stop. | built |
| Coverage | With `pytagshield[web]`, which pages load their tags through the server container and which bypass it. | built (in PyTagShield) |
| Server container lint | Duplicate server tags, tags without triggers, unused variables, tags sending without a consent check. | planned |

## 5. How it is all reported

One report (`--json-out`, `--markdown-out`), in this order:

1. **Overview**, in three parts:
   - *What is possible*: pages by type, clickable elements by region and fold, how they can be targeted, the conversion flow.
   - *What is done*: tag ids sending, events collected, tagging methods in use, interactions tracked, the server path.
   - *What is not done correctly*: counts per issue type, and the most serious issues in one line each.
2. **Since the last audit** (reruns): fixed, still open, new, reopened, not rechecked; findings open the longest.
3. **Tagging issues**, in four groups, one line per rule with the pages affected, an example and the fix:
   - *Missing tags*: untracked pages, funnel steps or interactions, a tag missing on some pages or viewports, tags that stopped since the last audit.
   - *Too many tags*: several GA4 measurement ids, several or doubled containers, page_view sent twice, Universal Analytics code still sending, test events, unapproved vendors.
   - *Conflicting tags*: browser and server sending the same events, gtag.js and GTM configuring one id, client or session id changing in the flow, shown and tracked values disagreeing.
   - *Tag present but not configured*: purchases without value or items, values read before they are set, `undefined` values, GA4 naming limits, fragile triggers, outliers that make reports confusing.
4. **Other findings**: security, URLs, SEO, performance.
5. **Audit details**: stage table, red flags, coverage by region, the conversion flow table, Lighthouse medians, third parties and cookies, tag paths.
6. **All findings, page by page**, with evidence.

Severity decides the order (high, medium, low, info); at equal severity,
security comes first and SEO last. `--fail-on high` makes the command exit 1
for CI.

## Built for reruns

| What reruns | What is reused |
| --- | --- |
| Browser renders, clicks, the conversion flow, consent run, Lighthouse CI: always, because tags change without the page changing. | MudFish revalidates unchanged pages instead of downloading them; QuillSift reuses extractions of unchanged content. |

Each finding has a stable identity (stage, rule, URL, tag, and what it is
about), so a rerun can say what got fixed. A finding counts as fixed only
when its page was audited again and its stage ran.

## Planned

- PyTagShield: server container lint (above).
- OmniPilot: app journeys as an optional evidence source.
- Alerts: a webhook or chat message when a rerun finds new high findings.
