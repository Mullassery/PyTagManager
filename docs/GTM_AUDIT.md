# GTM container audit (`gtm inspect`)

`pytagmanager gtm inspect container.json` reads a GTM container export and
reports tagging mistakes before anything runs. Each finding explains itself:

```
== HIGH (22) ==============================================
  6. GA4 event name breaks GA4 naming rules
     Where:          tag 'GA4 - Add To Cart'  [ga4_event_name_invalid | ga4_data_quality | confirmed]
     What's wrong:   GA4 event name 'Add To Cart' on tag 'GA4 - Add To Cart' breaks GA4 naming rules; try 'add_to_cart'.
     Why it matters: GA4 event names must start with a letter, use only letters, numbers and underscores, ...
     How to fix:     Rename the event in snake_case, e.g. 'Add To Cart' → 'add_to_cart'.
     Evidence:       tagId=3, eventName='Add To Cart'
```

Options:

| Option | Effect |
|---|---|
| `--brief` | One line per finding (code, title, object, message). |
| `--min-severity medium` | Hide findings below a severity. |
| `--fail-on high` | Exit 1 if any finding is at or above that severity (CI gate). |
| `--environments env.json` | GTM environments (the API's `environments.list` response, or a list of names). Turns on the environment checks below. |
| `--format json` | Machine-readable; each finding has `title`, `impact`, `fix_steps`, `category`, `object_name`, plus a `summary` of counts by severity. |

Findings are sorted most severe first. The wording lives in one catalog,
`pytagmanager.gtm.EXPLANATIONS`, so text, JSON and downstream consumers
all use the same explanation.

## Why the audit was reworked (gaps found on 2026-12-13)

The previous inspector was rechecked against two containers in the real GTM
export shape (`tests/python/fixtures/gtm/`):

* a **clean** container, which should produce no findings;
* a **misconfigured** container with 30+ deliberate mistakes, each object
  annotated with the finding it should produce.

Baseline result: on the clean container it reported **3 findings, all false**.
On the misconfigured container it caught **2** of the planted mistakes and
reported **9 false "missing trigger" errors**.

| # | Gap in the old checks | Effect | Now |
|---|---|---|---|
| 1 | GTM's built-in trigger IDs (All Pages `2147479553`, Consent Init `2147479572`, Init `2147479573`) were not recognised | Every tag on All Pages was reported as a **high** "dangling trigger": false positives on virtually every real container | Built-in IDs resolve |
| 2 | Nested `LIST`/`MAP` parameters (GA4 `eventSettingsTable`, lookup tables, config settings) were never read | Typos in GA4 event parameters (`{{DLV - ecommerce.valeu}}`) went unnoticed | Parameters walked recursively |
| 3 | Variable references were only checked in tags | Broken references in trigger filters and in other variables were missed | Tags, triggers and variables all checked |
| 4 | Variable names were matched after replacing `_` with a space | `{{dlv_currency}}` could be reported as undefined while `{{dlv currency}}` was accepted, the opposite of what GTM does | Exact-name matching, plus a "Did you mean…?" hint |
| 5 | The `builtInVariable` list was read by type (`CLICK_URL`), not by name | Using a built-in that isn't enabled (`{{Click Classes}}`) was never detected | `builtin_variable_not_enabled` |
| 6 | `blockingTriggerId` was ignored | Triggers used only as exceptions were reported as unused, missing blocking triggers went undetected, and tags blocked by their own trigger were missed | Blocking triggers checked |
| 7 | `duplicate_measurement_id` fired whenever a GA4 event tag and the Google tag shared an ID | That's the normal setup, so it was noise on every container | Only Google/config tags that duplicate an ID |
| 8 | No GA4 naming rules | Invalid, reserved and capitalised event or parameter names (dropped or split in GA4) were not reported | `ga4_event_name_*`, `ga4_parameter_name_*`, `ga4_too_many_parameters` |
| 9 | No data-quality checks on GA4 tags | Missing `transaction_id`/`items`/`currency`, duplicate `page_view`, missing or malformed Measurement ID (including `UA-` IDs and constants with spaces or lowercase letters) were not reported | `ga4_ecommerce_missing_params`, `ga4_duplicate_page_view`, `invalid_measurement_id`, … |
| 10 | No trigger-condition checks | Blank or space-padded Custom Event names, broken regex, and lookaround syntax that GTM's RE2 engine rejects were not reported | `custom_event_*`, `invalid_trigger_regex`, `trigger_regex_unsupported_syntax` |
| 11 | No variable-definition checks | Bracket-syntax dataLayer paths, Data Layer Version 1, Custom JS that isn't `function(){return …}`, lookup tables without a default, self-references and unused variables were not reported | `datalayer_variable_*`, `custom_js_variable_invalid`, … |
| 12 | Custom HTML was not inspected | JavaScript without `<script>`, hard-coded gtag/GA, nested GTM containers and `document.write` were not reported | `custom_html_*` |
| 13 | No consent or privacy checks | Third-party pixels without a consent requirement, tracking tags on Consent Initialization, containers with no consent setup, and likely PII sent to GA4 were not reported | `marketing_tag_without_consent_check`, `tag_on_consent_init_trigger`, `no_consent_configuration`, `pii_in_ga4_parameter` |
| 14 | Tag sequencing, schedules and Ads conversion IDs were not inspected | A paused or deleted setup/cleanup tag, an expired schedule, or a missing Conversion ID/Label silently stopped data | `sequenced_tag_*`, `tag_schedule_expired`, `ads_conversion_missing_ids` |
| 15 | Trigger groups, timers, History Change and custom templates were not inspected | Members of a trigger group were reported as unused (false positive); a group waiting on a deleted trigger, a timer with no limit (event flood), a Google tag re-fired on History Change (double SPA page views), and a tag whose custom template wasn't exported all went unreported | `trigger_group_missing_member`, `timer_trigger_unlimited`, `google_tag_on_history_change`, `custom_template_missing` |
| 16 | Measurement IDs coming from a Lookup / RegEx table were not resolved | A staging or `UA-` ID in one row or in the default was never checked | Every row and the default are checked; the finding names the row |
| 17 | Tag firing options were ignored | A click/event tag set to "Once per page" silently dropped every interaction after the first; pixel base code on a repeating trigger re-initialised the pixel | `tag_fires_once_per_page`, `pixel_base_code_repeats` |
| 18 | Link-click and form triggers' settings were ignored | Pixels and Custom HTML on a link/form trigger without "Wait for Tags" lost hits when the page navigated; long waits slowed the site; forms without "Check Validation" over-counted leads | `click_trigger_no_wait_for_tags`, `wait_for_tags_timeout_long`, `form_trigger_no_validation_check` |
| 19 | Environments and workspaces were not considered | A workspace draft was audited as if it were live; staging/dev traffic went to the production property; `{{Environment Name}}` lookups missed environments or kept stale rows | `export_is_workspace_draft`, `measurement_id_not_environment_aware`, `environment_not_mapped`, `environment_lookup_unknown_row` |
| 20 | Custom template parameters and code were not read | Empty required fields, values in fields the template no longer defines, templates that never call `data.gtmOnSuccess()`, and "any URL" permissions went unreported | `custom_template_required_param_missing`, `custom_template_unknown_param`, `custom_template_no_success_callback`, `custom_template_broad_permissions` |
| 21 | Lookup tables nested in lookup tables were not followed, and loops between variables were not detected | A bad ID two tables deep was missed; variables that referenced each other in a loop silently returned undefined | Nested lookups followed up to 5 levels, with the full path in the finding; `variable_reference_cycle` |
| 22 | Findings were printed in discovery order with a terse remediation line | Hard to see which problems mattered or what they broke | Severity-grouped output with Where / What's wrong / Why it matters / How to fix |

After the rework, the clean container produces 0 findings and every planted
mistake is reported.

## How the recheck is enforced

`tests/python/test_gtm_audit.py`:

* **Clean container → zero findings.** Guards against false positives.
* **Annotated container.** Each object's `notes` says `expect: code + code`;
  the test fails and lists any mistake that wasn't reported.
* **62 single-mistake variants.** Each one applies one tagging error to the
  clean container (hyphenated event name, 41-character name, `google_`
  prefix, auto-collected event, capitals, reserved and space-containing
  parameters, 26 parameters, literal email, PII via a variable, typo,
  disabled built-in, deleted trigger, self-blocking tag, lookbehind regex,
  broken regex, Custom Event with no filter, padded event name,
  self-referencing variable, bracket path, DL v1, bad Custom JS, lookup
  without default, unused variable, manual `page_view`, lowercase ID,
  `UA-` ID, duplicate Google tag, missing Measurement ID, missing
  `transaction_id`, duplicate purchase tag, HTML without `<script>`, gtag in
  HTML, nested GTM, `document.write`, pixel with no consent setup, pixel
  without consent when a CMP is present, tracking on Consent Init, expired
  schedule, missing or paused setup tag, Ads tag without a label, missing
  event name, trigger group with a deleted or no member, unlimited timer,
  Google tag on History Change, missing custom template, bad lookup-table
  row, bad lookup-table default, once-per-page click tag, pixel base code on
  a repeating trigger, link trigger without wait, long wait, form without
  validation, workspace draft, empty required template field, renamed
  template field, template without `gtmOnSuccess`, any-URL template
  permission, bad ID in a nested lookup, variable loop). Environment checks
  have their own tests with an environments list: missing environment,
  stale row, hard-coded ID.
* **17 negative variants.** Correct patterns that must stay silent:
  `send_page_view=false` with a manual `page_view`, ecommerce read from the
  dataLayer, `document.write` with support enabled, a pixel that requires
  consent, Ads IDs from a Constant, a future schedule, a dynamic event name,
  trigger-group members, a timer with a limit, a custom template that is
  exported, a lookup table whose rows are all valid IDs, a purchase tag set
  to once per page, pixel base code once on All Pages, a link trigger that
  waits 2 s, a validated form trigger, a fully filled template tag, a valid
  nested lookup, and an environment lookup that covers every environment.
* **Catalog coverage.** Every code in `EXPLANATIONS` must be exercised by a
  test and have a category.

## Known limits (not covered yet)

* **Custom templates**: required fields, unknown fields, the success
  callback and URL permissions are checked. The template's sandboxed code
  isn't run or otherwise analysed. Server-side containers aren't covered.
* **Regex**: validated with Python `re` plus a check for RE2-unsupported
  constructs. That approximates RE2; it isn't RE2.
* **Lookup tables** are followed through nested tables (up to 5 levels),
  for Measurement IDs only. Other parameters aren't resolved.
* **SPA double page views** are detected statically only when the Google
  tag itself fires on History Change. A manual `page_view` tag on History
  Change combined with enhanced-measurement history tracking is configured
  in GA4, not GTM, so use `diagnose` (runtime `duplicate_analytics_request`).
* **Consent timing** (a banner loading late, tags firing before a choice) is
  runtime behaviour: use `cmp audit` and the `ConsentTagAuditor`. The static
  consent checks only show that the configuration is missing.
* PII detection uses names and patterns (`suspected` confidence). It flags
  likely cases; it can't prove a value is personal data.
* **Environments** come from an export plus an optional environments list.
  Whether an environment is published, and which version it serves, needs
  the GTM API and isn't checked. The "same ID everywhere" check is
  `suspected`: GA4 data filters can separate test traffic too.
* **Firing options**: "Once per page" on a repeating trigger is flagged as
  `suspected`, because some tags do mean to count only the first
  interaction. Naturally once-only events (purchase, sign_up, login,
  generate_lead, …) are exempt.
