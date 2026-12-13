"""Deterministic audit of an exported GTM container for tagging mistakes.

Every finding carries a plain-language explanation: a short title, what is
wrong with the specific object, why it matters for the data, and the fix.
Explanations come from ``EXPLANATIONS`` so the wording stays consistent
across text, JSON, and downstream consumers.

The audit reads the real GTM export shape: nested ``LIST``/``MAP``
parameters, built-in trigger IDs (All Pages, Initialization, Consent
Initialization), ``blockingTriggerId``, tag sequencing, consent settings,
and the ``builtInVariable`` list of enabled built-ins.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from .container import _items, _version

SEVERITY_ORDER = ("critical", "high", "medium", "low", "informational")

# Trigger IDs GTM uses for its built-in triggers. They never appear in the
# exported ``trigger`` list, so they must not be reported as missing.
BUILTIN_TRIGGER_IDS = {
    "2147479553": "All Pages",
    "2147479572": "Consent Initialization - All Pages",
    "2147479573": "Initialization - All Pages",
}
_ALL_PAGES = "2147479553"
_CONSENT_INIT = "2147479572"

# Names GTM gives its built-in variables. A reference to one of these only
# resolves when the built-in is enabled in the container.
GTM_BUILTIN_VARIABLE_NAMES = frozenset(
    {
        "Page URL",
        "Page Hostname",
        "Page Path",
        "Referrer",
        "Event",
        "Click Element",
        "Click Classes",
        "Click ID",
        "Click Target",
        "Click URL",
        "Click Text",
        "Form Element",
        "Form Classes",
        "Form ID",
        "Form Target",
        "Form URL",
        "Form Text",
        "Error Message",
        "Error URL",
        "Error Line",
        "Debug Mode",
        "Container ID",
        "Container Version",
        "Environment Name",
        "HTML ID",
        "Random Number",
        "New History Fragment",
        "Old History Fragment",
        "New History State",
        "Old History State",
        "History Source",
        "Video Provider",
        "Video Status",
        "Video URL",
        "Video Title",
        "Video Duration",
        "Video Current Time",
        "Video Percent",
        "Video Visible",
        "Scroll Depth Threshold",
        "Scroll Depth Units",
        "Scroll Direction",
        "Percent Visible",
        "On-Screen Duration",
        "Event Name",
    }
)

_REF_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_SINGLE_REF_RE = re.compile(r"^\s*\{\{\s*([^{}]+?)\s*\}\}\s*$")
_GA4_ID_RE = re.compile(r"^G-[A-Z0-9]{4,}$")
_GOOGLE_TAG_ID_RE = re.compile(r"^(?:G|AW|GT|DC)-[A-Z0-9-]{4,}$")
_GA4_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
_GA4_RESERVED_EVENTS = frozenset(
    {
        "ad_activeview",
        "ad_click",
        "ad_exposure",
        "ad_impression",
        "ad_query",
        "ad_reward",
        "adunit_exposure",
        "app_background",
        "app_clear_data",
        "app_exception",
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
)
_GA4_RESERVED_PREFIXES = ("_", "firebase_", "ga_", "google_", "gtag.")
_GA4_MAX_EVENT_PARAMS = 25
_GA4_ECOMMERCE_EVENTS = frozenset(
    {
        "add_payment_info",
        "add_shipping_info",
        "add_to_cart",
        "add_to_wishlist",
        "begin_checkout",
        "purchase",
        "refund",
        "remove_from_cart",
        "select_item",
        "select_promotion",
        "view_cart",
        "view_item",
        "view_item_list",
        "view_promotion",
    }
)
_GA4_TRANSACTION_EVENTS = frozenset({"purchase", "refund"})
# Events where GA4 documents ``items`` as required (promotions and refunds excluded).
_GA4_ITEMS_REQUIRED = frozenset(
    {
        "add_payment_info",
        "add_shipping_info",
        "add_to_cart",
        "add_to_wishlist",
        "begin_checkout",
        "purchase",
        "remove_from_cart",
        "select_item",
        "view_cart",
        "view_item",
        "view_item_list",
    }
)
_GA4_VALUE_EVENTS = frozenset(
    {
        "add_payment_info",
        "add_shipping_info",
        "add_to_cart",
        "add_to_wishlist",
        "begin_checkout",
        "purchase",
        "refund",
        "remove_from_cart",
        "view_cart",
        "view_item",
    }
)
_PII_NAME_RE = re.compile(
    r"(?:^|[_\s.-])(?:e_?mail|phone|tel|mobile|first_?name|last_?name|full_?name|"
    r"surname|street|address|postcode|zip_?code|ssn|dob|birth_?date|passport)(?:$|[_\s.-])",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_JS_LIKE_RE = re.compile(
    r"(?:function\s*\(|=>|\bwindow\.|\bdocument\.|\bvar\s|\bconst\s|\blet\s|\w+\s*\([^)]*\)\s*;)"
)
_HARDCODED_ANALYTICS_RE = re.compile(
    r"googletagmanager\.com/gtag/js|gtag\(\s*['\"]config['\"]|google-analytics\.com/analytics\.js"
    r"|\bga\(\s*['\"]create['\"]",
    re.IGNORECASE,
)
_NESTED_CONTAINER_RE = re.compile(r"googletagmanager\.com/gtm\.js", re.IGNORECASE)
_MARKETING_HTML_RE = re.compile(
    r"\bfbq\(|connect\.facebook\.net|\bttq\.|analytics\.tiktok\.com|snap\.licdn\.com"
    r"|_linkedin_partner_id|bat\.bing\.com|\buetq\b|static\.ads-twitter\.com|\btwq\("
    r"|\bpintrk\(|googleadservices\.com|doubleclick\.net|criteo|taboola|outbrain"
    r"|sc-static\.net|\bsnaptr\(",
    re.IGNORECASE,
)
_RE2_UNSUPPORTED_RE = re.compile(r"\(\?<?[=!]|\\[1-9]")
_REGEX_FILTER_TYPES = frozenset({"MATCH_REGEX", "MATCH_REGEX_IGNORE_CASE"})
# Trigger types that can fire many times on one page load.
_REPEATABLE_TRIGGER_TYPES = frozenset(
    {
        "CLICK",
        "LINK_CLICK",
        "FORM_SUBMISSION",
        "CUSTOM_EVENT",
        "HISTORY_CHANGE",
        "SCROLL_DEPTH",
        "ELEMENT_VISIBILITY",
        "YOU_TUBE_VIDEO",
        "TIMER",
        "JS_ERROR",
    }
)
# Events that legitimately happen once per page load.
_ONCE_NATURAL_EVENTS = frozenset(
    {"purchase", "refund", "sign_up", "login", "generate_lead", "tutorial_complete"}
)
# Tag types that send with sendBeacon/keepalive and survive navigation.
_BEACON_TAG_TYPES = frozenset({"gaawe", "googtag", "gaawc"})
_PIXEL_BASE_RE = re.compile(
    r"fbq\(\s*['\"]init|\bttq\.load\(|pintrk\(\s*['\"]load|_linkedin_partner_id"
    r"|bat\.bing\.com/bat\.js|snaptr\(\s*['\"]init|twq\(\s*['\"](?:init|config)"
    r"|static\.hotjar\.com|clarity\.ms/tag",
    re.IGNORECASE,
)
_BUILTIN_TRIGGER_TYPES = {
    "2147479553": "PAGEVIEW",
    "2147479572": "CONSENT_INIT",
    "2147479573": "INIT",
}
_NON_USER_ENVIRONMENT_TYPES = frozenset({"live", "latest", "workspace"})
_BROAD_PERMISSIONS = frozenset(
    {"send_pixel", "inject_script", "inject_hidden_iframe", "send_beacon"}
)
_TEMPLATE_SECTION_RE = re.compile(r"^___([A-Z0-9_]+)___[ \t]*$", re.MULTILINE)
_MAX_LOOKUP_DEPTH = 5

_GOOGLE_CONFIG_TYPES = frozenset({"googtag", "gaawc"})
_GOOGLE_MARKETING_TYPES = frozenset({"awct", "sp", "flc", "fls", "gclidw"})


@dataclass(frozen=True)
class Explanation:
    title: str
    impact: str
    fix_steps: tuple[str, ...]


def _x(title: str, impact: str, *steps: str) -> Explanation:
    return Explanation(title, impact, tuple(steps))


# One entry per finding code. ``impact`` answers "what goes wrong in my data
# if I ignore this"; ``fix_steps`` are concrete clicks/edits in GTM.
EXPLANATIONS: dict[str, Explanation] = {
    # --- triggering -------------------------------------------------------
    "tag_without_trigger": _x(
        "Tag can never fire",
        "The tag has no firing trigger, so it sends nothing. Any report that depends on it stays empty.",
        "Open the tag in GTM and add the trigger it was meant to use.",
        "If the tag is obsolete, delete it so it doesn't confuse later audits.",
    ),
    "dangling_trigger_reference": _x(
        "Tag points at a trigger that no longer exists",
        "A deleted trigger usually means the tag silently stopped firing (missing firing trigger) "
        "or stopped being blocked (missing blocking trigger).",
        "Open the tag and re-select the intended trigger.",
        "Re-export the container and run the audit again to confirm the reference resolves.",
    ),
    "tag_blocked_by_own_trigger": _x(
        "Tag is blocked by the same trigger that fires it",
        "In GTM a blocking (exception) trigger always wins, so the tag never fires on that trigger.",
        "Remove the trigger from either 'Firing' or 'Exceptions' on the tag.",
        "If you need to exclude some pages, create a separate exception trigger with that condition.",
    ),
    "trigger_without_tag": _x(
        "Trigger is not used by any tag",
        "Harmless on its own, but often a sign that the tag which should use it was deleted or rewired.",
        "Check whether a tag is missing this trigger; otherwise delete the trigger.",
    ),
    "custom_event_trigger_empty": _x(
        "Custom Event trigger has no event name",
        "A Custom Event trigger with a blank event name never matches the dataLayer events you expect, "
        "so its tags don't fire.",
        "Set 'Event name' to the exact value pushed as `event` in the dataLayer (case-sensitive).",
    ),
    "custom_event_name_whitespace": _x(
        "Custom Event name has stray spaces",
        "GTM compares event names exactly. 'add_to_cart ' (with a trailing space) does not match "
        "'add_to_cart', so the trigger never fires.",
        "Edit the trigger and delete the leading/trailing spaces in 'Event name'.",
    ),
    "invalid_trigger_regex": _x(
        "Trigger regex is broken",
        "GTM cannot evaluate an invalid regular expression, so the condition never matches and the tags don't fire.",
        "Fix the pattern (unbalanced brackets or parentheses are the usual cause).",
        "Test it against a few real URLs or values before publishing.",
    ),
    "trigger_regex_unsupported_syntax": _x(
        "Trigger regex uses syntax GTM does not support",
        "GTM evaluates trigger regex with RE2, which has no lookahead/lookbehind or backreferences. "
        "The condition will not behave the way it reads.",
        "Rewrite the pattern without (?=, (?!, (?<=, (?<! or \\1.",
        "If you need an exclusion, add a second condition with 'does not match RegEx'.",
    ),
    "tag_on_consent_init_trigger": _x(
        "Non-consent tag fires on Consent Initialization",
        "Consent Initialization runs before the visitor's consent state is set. A tracking tag here can "
        "fire before the consent banner has applied defaults.",
        "Move the tag to 'Initialization - All Pages' or 'All Pages'.",
        "Keep only the CMP / consent-default tags on Consent Initialization.",
    ),
    "tag_schedule_expired": _x(
        "Tag schedule has ended",
        "The tag's end date is in the past, so it will never fire again even though it still looks active.",
        "Remove the schedule or update the end date in Advanced Settings → Tag firing schedule.",
        "Delete the tag if the campaign is over.",
    ),
    "trigger_group_missing_member": _x(
        "Trigger group waits for a trigger that doesn't exist",
        "A trigger group fires only after every member trigger has fired. A deleted member means the "
        "group, and every tag on it, never fires.",
        "Open the trigger group and re-add the intended triggers, or remove the stale reference.",
    ),
    "timer_trigger_unlimited": _x(
        "Timer trigger has no limit",
        "A timer without a limit keeps firing for as long as the page is open. Long sessions send "
        "hundreds of events, inflate event counts and can hit GA4 quotas.",
        "Set 'Limit' on the timer trigger (e.g. 1 for a single 'engaged 30s' event).",
    ),
    "google_tag_on_history_change": _x(
        "Google tag also fires on History Change",
        "Re-firing the Google tag on route changes sends page_view, and GA4 enhanced measurement already "
        "sends page_view on browser history changes. Single-page apps then count each view twice.",
        "Keep the Google tag on 'Initialization - All Pages' only.",
        "Either rely on enhanced measurement ('page changes based on browser history events'), or turn "
        "that off and send page_view from one dedicated GA4 event tag on History Change.",
    ),
    "custom_template_missing": _x(
        "Tag uses a custom template that isn't in the container",
        "The tag's template was not exported or was deleted. Importing this container fails, or the tag "
        "cannot run.",
        "Re-add the template from the Community Template Gallery (or re-import it), then re-export.",
    ),
    "tag_fires_once_per_page": _x(
        "Tag fires only once per page but its trigger repeats",
        "With 'Once per page' only the first click/event on a page is sent. Every later add-to-cart, "
        "video progress or scroll threshold on the same page is lost.",
        "Open the tag → Advanced Settings → Tag firing options and choose 'Once per event'.",
    ),
    "pixel_base_code_repeats": _x(
        "Pixel base code can run repeatedly",
        "Base/initialisation code (fbq('init'), ttq.load, …) on a repeating trigger re-initialises the "
        "pixel and usually sends PageView again each time, inflating page views and audiences.",
        "Fire the base code once on All Pages (or Initialization), with 'Once per page'.",
        "Send interactions with separate event tags (fbq('track', …)) on the repeating trigger.",
    ),
    "click_trigger_no_wait_for_tags": _x(
        "Link/form trigger doesn't wait for tags",
        "When the click or submit navigates away, the browser can cancel requests that haven't finished. "
        "Pixels and Custom HTML tags (which don't use sendBeacon) then lose the hit.",
        "Edit the trigger, tick 'Wait for Tags' (max 2000 ms) and limit it with 'Enable this trigger when…'.",
        "Or move the hit to a tag type that sends with beacon (GA4).",
    ),
    "wait_for_tags_timeout_long": _x(
        "'Wait for Tags' delay is long",
        "Navigation is held for up to this long on every matching click, which visitors feel as a slow site.",
        "Lower 'Max wait time' to 2000 ms or less.",
    ),
    "form_trigger_no_validation_check": _x(
        "Form submission trigger fires on invalid submits",
        "Without 'Check Validation' the trigger fires even when the browser blocks the submit (empty "
        "required fields, bad email). Leads and sign-ups are over-counted.",
        "Edit the trigger and tick 'Check Validation'.",
    ),
    "export_is_workspace_draft": _x(
        "This export is an unpublished workspace",
        "A workspace export (containerVersionId 0) describes draft changes, not what is live. Findings may "
        "not match what visitors' browsers run today.",
        "Audit the published version too (Versions → Export), or publish before relying on the result.",
    ),
    "environment_not_mapped": _x(
        "Environment missing from an {{Environment Name}} lookup",
        "That environment falls through to the default (often the production ID) or to undefined, so its "
        "test traffic lands in production or nowhere.",
        "Add a row for the environment to the lookup table, with the ID meant for it.",
    ),
    "environment_lookup_unknown_row": _x(
        "Lookup row names an environment that doesn't exist",
        "The environment was renamed or deleted, so the row never matches. Its environment now uses the default.",
        "Rename the row to the current environment name or delete it.",
    ),
    "measurement_id_not_environment_aware": _x(
        "Same Measurement ID in every environment",
        "The container has staging/dev environments, but every Google/GA4 tag sends to one hard-coded ID. "
        "Test traffic from those environments mixes into production reports.",
        "Feed the ID from a Lookup table on {{Environment Name}} (or hostname) with a separate test property,",
        "or add a filter on 'Debug Mode' / internal traffic in GA4.",
    ),
    "custom_template_required_param_missing": _x(
        "Required template field is empty",
        "The template marks this field as required. Without it the tag fails validation in GTM or runs "
        "with a blank value (e.g. no pixel ID).",
        "Open the tag and fill in the field.",
    ),
    "custom_template_unknown_param": _x(
        "Tag sets a field the template doesn't define",
        "Usually the template was updated and the field renamed or removed; the value is ignored.",
        "Open the tag, re-enter the value in the template's current field, and save.",
    ),
    "custom_template_no_success_callback": _x(
        "Custom template never reports success",
        "Template code must call data.gtmOnSuccess(). Without it GTM shows the tag as 'still running', "
        "tag sequencing waits for it, and timeouts are reported as failures.",
        "Call data.gtmOnSuccess() when the tag finishes (and data.gtmOnFailure() on errors).",
    ),
    "custom_template_broad_permissions": _x(
        "Custom template may send data to any URL",
        "The template's permissions allow sending pixels or injecting scripts to any URL, so a template "
        "update can send data anywhere without a permissions review.",
        "In the template editor → Permissions, restrict the allowed URLs to the vendor's domains.",
    ),
    "variable_reference_cycle": _x(
        "Variables reference each other in a loop",
        "GTM cannot resolve a loop of variables; every variable in it returns undefined.",
        "Break the loop: one of the variables must read from a real source (dataLayer, DOM, constant).",
    ),
    "paused_tag": _x(
        "Tag is paused",
        "A paused tag sends nothing. If you expect its data, this is the reason it's missing.",
        "Unpause it if the pause was temporary; otherwise delete it.",
    ),
    "sequenced_tag_missing": _x(
        "Tag sequencing points at a tag that doesn't exist",
        "The setup/cleanup tag was renamed or deleted, so the sequence can't run as designed.",
        "Open Advanced Settings → Tag Sequencing and re-select the correct tag, or remove the sequence.",
    ),
    "sequenced_tag_paused": _x(
        "Tag sequencing uses a paused tag",
        "The paused setup/cleanup tag will not run. If 'don't fire if setup tag fails' is ticked, "
        "the main tag may not fire either.",
        "Unpause the sequenced tag or remove it from the sequence.",
    ),
    # --- variables --------------------------------------------------------
    "unresolved_variable": _x(
        "Reference to a variable that doesn't exist",
        "GTM resolves an unknown {{variable}} to undefined. The tag fires but sends an empty value, "
        "or the trigger condition never matches.",
        "Fix the spelling so it matches the variable name exactly (it is case- and space-sensitive).",
        "Or create the missing variable.",
    ),
    "builtin_variable_not_enabled": _x(
        "Built-in variable is used but not enabled",
        "GTM built-ins (Click Classes, Scroll Depth Threshold, …) only exist once enabled. Until then the "
        "reference resolves to undefined.",
        "In GTM go to Variables → Built-In Variables → Configure and tick it.",
    ),
    "variable_self_reference": _x(
        "Variable references itself",
        "A variable that reads its own value cannot resolve and returns undefined.",
        "Point the variable at its real source (a dataLayer key, DOM element or another variable).",
    ),
    "unused_variable": _x(
        "Variable is not used anywhere",
        "Not harmful, but unused variables clutter the container and are often left behind by a broken edit.",
        "Delete it, or confirm the tag that should use it isn't referencing a misspelled name.",
    ),
    "datalayer_variable_bad_path": _x(
        "dataLayer variable path uses the wrong syntax",
        "GTM reads nested dataLayer keys with dots only (ecommerce.items.0.price). Bracket syntax, spaces "
        "or a leading dot return undefined.",
        "Rewrite the key with dot notation, e.g. items[0].price → items.0.price.",
    ),
    "datalayer_variable_version_1": _x(
        "dataLayer variable uses Version 1",
        "Version 1 cannot read nested keys and does not merge successive pushes, so values are often missing.",
        "Edit the variable and set 'Data Layer Version' to Version 2.",
    ),
    "custom_js_variable_invalid": _x(
        "Custom JavaScript variable is not a function that returns a value",
        "GTM requires `function() { … return value; }`. Anything else saves as an error or returns undefined.",
        "Wrap the code as `function() { … return result; }`.",
    ),
    "lookup_table_no_default": _x(
        "Lookup table has no default value",
        "Any input not listed in the table returns undefined, which then sends an empty value or matches nothing.",
        "Tick 'Set Default Value' and choose a safe fallback (or an explicit 'unknown').",
    ),
    "variable_value_whitespace": _x(
        "Constant value has leading or trailing spaces",
        "Spaces become part of the value. IDs, hostnames and event names with spaces don't match.",
        "Edit the variable and remove the surrounding spaces.",
    ),
    # --- GA4 naming & data quality ---------------------------------------
    "ga4_event_missing_name": _x(
        "GA4 event tag has no event name",
        "GA4 rejects events without a name, so nothing from this tag reaches reports.",
        "Set 'Event Name' on the tag (use a recommended GA4 name where one exists).",
    ),
    "ga4_event_name_invalid": _x(
        "GA4 event name breaks GA4 naming rules",
        "GA4 event names must start with a letter, use only letters, numbers and underscores, and be at most "
        "40 characters. Invalid names are dropped or collected under a different name.",
        "Rename the event in snake_case, e.g. 'Add To Cart' → 'add_to_cart'.",
    ),
    "ga4_event_name_reserved": _x(
        "GA4 event name is reserved",
        "GA4 collects this event automatically or reserves the name/prefix. Sending it yourself is ignored "
        "or double-counts sessions and users.",
        "Pick a custom name that isn't reserved and doesn't start with _, ga_, google_ or firebase_.",
    ),
    "ga4_event_name_case": _x(
        "GA4 event name uses capital letters",
        "GA4 names are case-sensitive. 'Purchase' and 'purchase' become two separate events, and only the "
        "lowercase recommended names feed the built-in ecommerce reports.",
        "Use lowercase snake_case consistently.",
    ),
    "ga4_parameter_name_invalid": _x(
        "GA4 event parameter name breaks naming rules",
        "Parameter names must start with a letter and use only letters, numbers and underscores (max 40). "
        "Invalid parameters are dropped.",
        "Rename the parameter in snake_case, e.g. 'lead source' → 'lead_source'.",
    ),
    "ga4_parameter_name_reserved": _x(
        "GA4 event parameter uses a reserved prefix",
        "Parameters starting with _, ga_, google_ or firebase_ are reserved and dropped by GA4.",
        "Rename the parameter without the reserved prefix.",
    ),
    "ga4_too_many_parameters": _x(
        "GA4 event sends more than 25 parameters",
        "GA4 keeps at most 25 custom parameters per event; the rest are silently dropped.",
        "Remove parameters you don't report on, or move stable values to user properties.",
    ),
    "ga4_ecommerce_missing_params": _x(
        "GA4 ecommerce event is missing required fields",
        "Without transaction_id purchases aren't de-duplicated. Without items product reports are empty, "
        "and a value without currency is not counted as revenue.",
        "Add the missing parameters, or tick 'Send Ecommerce data' so the tag reads the dataLayer `ecommerce` object.",
    ),
    "ga4_duplicate_page_view": _x(
        "page_view is sent twice",
        "The Google tag already sends page_view automatically. A separate page_view event tag doubles page "
        "views and distorts engagement rate.",
        "Either delete the manual page_view tag,",
        "or set send_page_view = false in the Google tag's configuration settings (common for SPAs).",
    ),
    "ga4_event_missing_measurement_id": _x(
        "GA4 event tag has no Measurement ID",
        "Without a Measurement ID the event has no GA4 property to go to.",
        "Set 'Measurement ID' on the tag (ideally from a shared Constant variable).",
    ),
    "invalid_measurement_id": _x(
        "Measurement / tag ID is malformed",
        "GA4 expects an ID like G-XXXXXXX (uppercase, no spaces). A wrong ID sends data nowhere, or to a "
        "property you don't look at.",
        "Copy the ID from GA4 Admin → Data streams and paste it exactly.",
        "If it's a UA-… ID: Universal Analytics no longer processes data; replace it with the GA4 ID.",
    ),
    "pii_in_ga4_parameter": _x(
        "Possible personal data sent to GA4",
        "Google's terms forbid sending personally identifiable information (emails, phone numbers, names) "
        "to GA4. It creates a compliance risk and Google can delete the property's data.",
        "Remove the parameter, or send a hashed/pseudonymous identifier instead.",
    ),
    # --- duplication ------------------------------------------------------
    "duplicate_tag_name": _x(
        "Two tags have the same name",
        "Reviews, sequencing and exports refer to tags by name, so duplicates make it unclear which one changed.",
        "Rename one so every tag name is unique.",
    ),
    "duplicate_trigger_name": _x(
        "Two triggers have the same name",
        "It's easy to attach the wrong one to a tag.",
        "Rename or merge the triggers.",
    ),
    "duplicate_ga4_event_delivery": _x(
        "Same GA4 event sent by two tags on the same trigger",
        "Each occurrence is counted twice, so conversions, revenue and event counts are inflated.",
        "Keep one tag and delete or pause the other.",
    ),
    "duplicate_measurement_id": _x(
        "Same Measurement ID configured by more than one Google tag",
        "Two Google/config tags for one property usually load the property twice, so page views and "
        "sessions are double-counted.",
        "Keep a single Google tag per Measurement ID; point event tags at it.",
    ),
    # --- custom code ------------------------------------------------------
    "custom_html_missing_script_tag": _x(
        "Custom HTML contains JavaScript without a <script> tag",
        "GTM injects Custom HTML as HTML. Code without <script>…</script> is rendered as text and never runs.",
        "Wrap the code in <script>…</script>.",
    ),
    "custom_html_hardcoded_analytics": _x(
        "Custom HTML hard-codes Google Analytics",
        "Loading gtag.js or calling gtag('config') yourself bypasses GTM's native tag and consent checks, and "
        "usually double-counts when a Google tag exists too.",
        "Replace the snippet with GTM's built-in Google tag / GA4 event tags.",
    ),
    "custom_html_nested_container": _x(
        "Custom HTML loads another GTM container",
        "A container loaded inside a container has its own triggers and consent handling, which makes "
        "firing order and duplicates hard to reason about.",
        "Load the second container from the page source, or migrate its tags into this container.",
    ),
    "custom_html_document_write": _x(
        "Custom HTML uses document.write",
        "GTM loads asynchronously; document.write after page load can wipe the page or be ignored.",
        "Rewrite the snippet to create elements via the DOM, or enable 'Support document.write' if the vendor requires it.",
    ),
    # --- consent & privacy -----------------------------------------------
    "marketing_tag_without_consent_check": _x(
        "Marketing pixel has no consent requirement",
        "The container uses consent settings, but this third-party pixel doesn't require any consent, so it "
        "can fire for visitors who declined marketing cookies.",
        "Open the tag → Advanced Settings → Consent Settings → 'Require additional consent' and add ad_storage "
        "(and ad_user_data / ad_personalization where relevant).",
    ),
    "no_consent_configuration": _x(
        "Marketing pixels with no consent configuration in the container",
        "No tag declares consent requirements and nothing runs on Consent Initialization. If you operate in a "
        "region that needs consent, these pixels fire regardless of the visitor's choice.",
        "Add a CMP / consent-default tag on Consent Initialization.",
        "Then set 'Require additional consent' on the marketing tags.",
    ),
    "ads_conversion_missing_ids": _x(
        "Google Ads conversion tag is missing its Conversion ID or Label",
        "Without both values Google Ads cannot attribute the conversion, so it never shows in the account.",
        "Copy the Conversion ID and Label from Google Ads → Goals → Conversions → Tag setup.",
    ),
}

_CATEGORIES = {
    "triggering": {
        "tag_without_trigger",
        "dangling_trigger_reference",
        "tag_blocked_by_own_trigger",
        "trigger_without_tag",
        "custom_event_trigger_empty",
        "custom_event_name_whitespace",
        "invalid_trigger_regex",
        "trigger_regex_unsupported_syntax",
        "tag_on_consent_init_trigger",
        "tag_schedule_expired",
        "trigger_group_missing_member",
        "timer_trigger_unlimited",
        "paused_tag",
        "tag_fires_once_per_page",
        "click_trigger_no_wait_for_tags",
        "wait_for_tags_timeout_long",
        "form_trigger_no_validation_check",
        "sequenced_tag_missing",
        "sequenced_tag_paused",
    },
    "variables": {
        "unresolved_variable",
        "builtin_variable_not_enabled",
        "variable_self_reference",
        "variable_reference_cycle",
        "unused_variable",
        "datalayer_variable_bad_path",
        "datalayer_variable_version_1",
        "custom_js_variable_invalid",
        "lookup_table_no_default",
        "variable_value_whitespace",
    },
    "ga4_data_quality": {
        "ga4_event_missing_name",
        "ga4_event_name_invalid",
        "ga4_event_name_reserved",
        "ga4_event_name_case",
        "ga4_parameter_name_invalid",
        "ga4_parameter_name_reserved",
        "ga4_too_many_parameters",
        "ga4_ecommerce_missing_params",
        "ga4_duplicate_page_view",
        "google_tag_on_history_change",
        "ga4_event_missing_measurement_id",
        "invalid_measurement_id",
    },
    "duplication": {
        "duplicate_tag_name",
        "duplicate_trigger_name",
        "duplicate_ga4_event_delivery",
        "duplicate_measurement_id",
        "pixel_base_code_repeats",
    },
    "custom_code": {
        "custom_html_missing_script_tag",
        "custom_html_hardcoded_analytics",
        "custom_html_nested_container",
        "custom_html_document_write",
        "custom_template_missing",
        "custom_template_required_param_missing",
        "custom_template_unknown_param",
        "custom_template_no_success_callback",
        "custom_template_broad_permissions",
    },
    "environments": {
        "export_is_workspace_draft",
        "environment_not_mapped",
        "environment_lookup_unknown_row",
        "measurement_id_not_environment_aware",
    },
    "consent_privacy": {
        "marketing_tag_without_consent_check",
        "no_consent_configuration",
        "pii_in_ga4_parameter",
        "ads_conversion_missing_ids",
    },
}
CATEGORY_BY_CODE = {code: cat for cat, codes in _CATEGORIES.items() for code in codes}


@dataclass(frozen=True)
class GtmFinding:
    code: str
    severity: str
    confidence: str
    message: str
    evidence: tuple[str, ...]
    remediation: str
    object_type: str
    object_ids: tuple[str, ...] = ()
    object_name: str = ""

    @property
    def explanation(self) -> Explanation | None:
        return EXPLANATIONS.get(self.code)

    @property
    def title(self) -> str:
        exp = self.explanation
        return exp.title if exp else self.code.replace("_", " ").capitalize()

    @property
    def impact(self) -> str:
        exp = self.explanation
        return exp.impact if exp else ""

    @property
    def fix_steps(self) -> tuple[str, ...]:
        exp = self.explanation
        return exp.fix_steps if exp else (self.remediation,)

    @property
    def category(self) -> str:
        return CATEGORY_BY_CODE.get(self.code, "configuration")

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "title": self.title,
            "category": self.category,
            "severity": self.severity,
            "confidence": self.confidence,
            "message": self.message,
            "impact": self.impact,
            "fix_steps": list(self.fix_steps),
            "evidence": list(self.evidence),
            "remediation": self.remediation,
            "object_type": self.object_type,
            "object_name": self.object_name,
            "object_ids": list(self.object_ids),
        }


# --------------------------------------------------------------------------
# Export-shape helpers
# --------------------------------------------------------------------------


def _raw_param_entries(item: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return parameter entries in GTM's list form, accepting dict shorthand."""
    raw = item.get("parameter", item.get("parameters", []))
    if isinstance(raw, Mapping):
        return [{"key": str(k), "value": v} for k, v in raw.items()]
    if isinstance(raw, list):
        return [entry for entry in raw if isinstance(entry, Mapping)]
    return []


def _param(item: Mapping[str, Any], key: str) -> Any:
    for entry in _raw_param_entries(item):
        if entry.get("key") == key:
            if "value" in entry:
                return entry.get("value")
            if "list" in entry:
                return entry.get("list")
            if "map" in entry:
                return entry.get("map")
    return None


def _map_entry(entry: Any) -> dict[str, Any]:
    """Flatten one GTM ``MAP`` (``{"map": [{"key":..,"value":..}]}``) to a dict."""
    if not isinstance(entry, Mapping):
        return {}
    pairs = entry.get("map")
    if isinstance(pairs, list):
        return {
            str(p.get("key")): p.get("value")
            for p in pairs
            if isinstance(p, Mapping) and p.get("key") is not None
        }
    return {str(k): v for k, v in entry.items()}


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _refs_in(value: Any) -> set[str]:
    found: set[str] = set()
    for text in _strings(value):
        found.update(match.strip() for match in _REF_RE.findall(text))
    return found


def _id_list(tag: Mapping[str, Any], *keys: str) -> list[str]:
    for key in keys:
        if key in tag:
            value = tag.get(key)
            if isinstance(value, list):
                return [str(v) for v in value if v not in (None, "")]
            return [str(value)] if value not in (None, "") else []
    return []


def _is_true(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def _event_parameters(tag: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """Return GA4 event parameters as (name, value) pairs from either table shape."""
    result: list[tuple[str, Any]] = []
    for table_key in ("eventSettingsTable", "eventParameters"):
        table = _param(tag, table_key)
        if isinstance(table, list):
            for row in table:
                data = _map_entry(row)
                name = data.get("parameter", data.get("name"))
                if isinstance(name, str):
                    result.append((name, data.get("parameterValue", data.get("value"))))
        elif isinstance(table, Mapping):
            result.extend((str(k), v) for k, v in table.items())
    return result


def _config_settings(tag: Mapping[str, Any]) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    table = _param(tag, "configSettingsTable")
    if isinstance(table, list):
        for row in table:
            data = _map_entry(row)
            name = data.get("parameter", data.get("name"))
            if isinstance(name, str):
                settings[name] = data.get("parameterValue", data.get("value"))
    legacy = _param(tag, "sendPageView")
    if legacy is not None:
        settings.setdefault("send_page_view", legacy)
    return settings


def _consent_status(tag: Mapping[str, Any]) -> str:
    settings = tag.get("consentSettings")
    if isinstance(settings, Mapping):
        return str(settings.get("consentStatus", "NOT_SET")).upper()
    return "NOT_SET"


def _sequence_names(tag: Mapping[str, Any], key: str) -> list[str]:
    value = tag.get(key)
    if isinstance(value, Mapping):
        value = [value]
    names = []
    if isinstance(value, list):
        for entry in value:
            if isinstance(entry, Mapping) and isinstance(entry.get("tagName"), str):
                names.append(entry["tagName"])
    return names


# --------------------------------------------------------------------------
# Audit
# --------------------------------------------------------------------------


class _Collector:
    def __init__(self) -> None:
        self.findings: list[GtmFinding] = []

    def add(
        self,
        code: str,
        severity: str,
        confidence: str,
        message: str,
        evidence: tuple[str, ...],
        object_type: str,
        object_ids: tuple[str, ...],
        object_name: str = "",
        remediation: str | None = None,
    ) -> None:
        exp = EXPLANATIONS.get(code)
        self.findings.append(
            GtmFinding(
                code=code,
                severity=severity,
                confidence=confidence,
                message=message,
                evidence=evidence,
                remediation=remediation or (" ".join(exp.fix_steps) if exp else ""),
                object_type=object_type,
                object_ids=object_ids,
                object_name=object_name,
            )
        )


def analyze_container(
    document: Mapping[str, Any],
    *,
    now_ms: int | None = None,
    environments: Any = None,
) -> list[GtmFinding]:
    """Return deterministic misconfiguration findings for a GTM export.

    ``now_ms`` pins "now" for schedule checks (tests); defaults to wall clock.
    ``environments`` is optional: the GTM API ``environments.list`` response
    (``{"environment": [...]}``), a list of environment objects, or a list of
    names. It enables the environment-awareness checks.
    Findings are sorted most severe first.
    """
    now = int(time.time() * 1000) if now_ms is None else now_ms
    version = _version(document)
    tags = _items(version, "tag")
    triggers = _items(version, "trigger")
    variables = _items(version, "variable")
    out = _Collector()

    variables_by_name = {str(v.get("name")): v for v in variables if isinstance(v.get("name"), str)}
    builtin_list_present = isinstance(version.get("builtInVariable"), list)
    enabled_builtins = {
        str(item.get("name"))
        for item in _items(version, "builtInVariable")
        if isinstance(item.get("name"), str)
    }
    tag_names = {str(t.get("tagId", "")): str(t.get("name", "")) for t in tags}
    tags_by_name = {str(t.get("name")): t for t in tags if isinstance(t.get("name"), str)}
    trigger_ids = {str(t.get("triggerId")) for t in triggers if t.get("triggerId") is not None}
    templates_by_id = {
        str(t.get("templateId")): t
        for t in _items(version, "customTemplate")
        if t.get("templateId")
    }
    trigger_types = dict(_BUILTIN_TRIGGER_TYPES)
    trigger_types.update(
        {str(t.get("triggerId")): str(t.get("type", "")).upper() for t in triggers}
    )

    def resolve_constant(value: Any) -> Any:
        if isinstance(value, str):
            match = _SINGLE_REF_RE.match(value)
            if match:
                var = variables_by_name.get(match.group(1).strip())
                if var is not None and var.get("type") == "c":
                    return _param(var, "value")
        return value

    def resolve_candidates(
        value: Any, _seen: frozenset[str] = frozenset()
    ) -> list[tuple[str, str]]:
        """Concrete values a parameter can take: literal, Constant, or every
        output (and default) of Lookup / RegEx tables, following nested tables
        up to ``_MAX_LOOKUP_DEPTH`` levels. Each value carries the path that
        produces it."""
        if not isinstance(value, str):
            return []
        match = _SINGLE_REF_RE.match(value)
        if not match:
            return [] if "{{" in value else [("", value)]
        ref = match.group(1).strip()
        var = variables_by_name.get(ref)
        if var is None or ref in _seen or len(_seen) >= _MAX_LOOKUP_DEPTH:
            return []
        seen = _seen | {ref}
        if var.get("type") == "c":
            const = _param(var, "value")
            return [(f"via {value}", const)] if isinstance(const, str) else []
        if var.get("type") not in {"smm", "remm"}:
            return []
        branches: list[tuple[str, Any]] = []
        rows = _param(var, "map")
        for row in rows if isinstance(rows, list) else []:
            data = _map_entry(row)
            branches.append((f"via {value} when input is {data.get('key')!r}", data.get("value")))
        if _is_true(_param(var, "setDefaultValue")):
            branches.append((f"via {value} default", _param(var, "defaultValue")))
        result: list[tuple[str, str]] = []
        for label, branch in branches:
            for inner_label, inner in resolve_candidates(branch, seen):
                result.append((f"{label} → {inner_label}" if inner_label else label, inner))
        return result

    def is_environment_aware(value: Any) -> bool:
        return len({v.strip().upper() for _, v in resolve_candidates(value)}) > 1 or (
            isinstance(value, str) and "{{" in value and not resolve_candidates(value)
        )

    # --- duplicate names ---------------------------------------------------
    for kind, items, id_key, code, severity in (
        ("tag", tags, "tagId", "duplicate_tag_name", "medium"),
        ("trigger", triggers, "triggerId", "duplicate_trigger_name", "low"),
    ):
        seen: dict[str, list[tuple[str, str]]] = {}
        for item in items:
            name = str(item.get("name", ""))
            if name:
                seen.setdefault(name.casefold(), []).append((str(item.get(id_key, "")), name))
        for entries in seen.values():
            if len(entries) > 1:
                ids = tuple(e[0] for e in entries)
                out.add(
                    code,
                    severity,
                    "confirmed",
                    f"{len(entries)} {kind}s are named {entries[0][1]!r}.",
                    tuple(f"{id_key}={i}" for i in ids),
                    kind,
                    ids,
                    entries[0][1],
                )

    # --- references (tags, triggers, variables) ----------------------------
    all_refs: dict[str, set[str]] = {}  # ref -> referencing object labels

    def check_refs(obj_type: str, obj_id: str, obj_name: str, payload: Any) -> None:
        for ref in sorted(_refs_in(payload)):
            all_refs.setdefault(ref, set()).add(f"{obj_type}:{obj_id}")
            if ref.startswith("_"):
                continue  # GTM-internal, e.g. {{_event}}
            if ref in variables_by_name:
                if obj_type == "variable" and ref == obj_name:
                    out.add(
                        "variable_self_reference",
                        "high",
                        "confirmed",
                        f"Variable {obj_name!r} references itself ({{{{{ref}}}}}).",
                        (f"variableId={obj_id}",),
                        "variable",
                        (obj_id,),
                        obj_name,
                    )
                continue
            if builtin_list_present:
                if ref in enabled_builtins:
                    continue
                if ref in GTM_BUILTIN_VARIABLE_NAMES:
                    out.add(
                        "builtin_variable_not_enabled",
                        "high",
                        "confirmed",
                        f"{obj_type.capitalize()} {obj_name!r} uses built-in {{{{{ref}}}}}, "
                        "which is not enabled in this container.",
                        (f"{obj_type}Id={obj_id}", f"variable={ref}"),
                        obj_type,
                        (obj_id,),
                        obj_name,
                    )
                    continue
            elif ref in GTM_BUILTIN_VARIABLE_NAMES:
                continue
            near = _closest(ref, list(variables_by_name) + sorted(enabled_builtins))
            hint = f" Did you mean {{{{{near}}}}}?" if near else ""
            out.add(
                "unresolved_variable",
                "high",
                "high-confidence",
                f"{obj_type.capitalize()} {obj_name!r} references undefined variable "
                f"{{{{{ref}}}}}.{hint}",
                (f"{obj_type}Id={obj_id}", f"variable={ref}")
                + ((f"closest_match={near}",) if near else ()),
                obj_type,
                (obj_id,),
                obj_name,
            )

    for tag in tags:
        check_refs(
            "tag",
            str(tag.get("tagId", "")),
            str(tag.get("name", "")),
            tag.get("parameter", tag.get("parameters")),
        )
    for trigger in triggers:
        payload = [
            trigger.get(k) for k in ("filter", "customEventFilter", "autoEventFilter", "parameter")
        ]
        check_refs(
            "trigger", str(trigger.get("triggerId", "")), str(trigger.get("name", "")), payload
        )
    for var in variables:
        check_refs(
            "variable",
            str(var.get("variableId", "")),
            str(var.get("name", "")),
            var.get("parameter", var.get("parameters")),
        )

    # --- variable reference cycles (A -> B -> A) ----------------------------
    var_graph = {
        name: {
            r for r in _refs_in(v.get("parameter", v.get("parameters"))) if r in variables_by_name
        }
        for name, v in variables_by_name.items()
    }
    reported_cycles: set[tuple[str, ...]] = set()

    def walk(node: str, path: list[str]) -> None:
        for nxt in sorted(var_graph.get(node, ())):
            if nxt in path:
                cycle = path[path.index(nxt) :]
                if len(cycle) < 2:
                    continue  # self-reference is reported separately
                start = cycle.index(min(cycle))
                key = tuple(cycle[start:] + cycle[:start])
                if key not in reported_cycles:
                    reported_cycles.add(key)
                    ids = tuple(str(variables_by_name[n].get("variableId", "")) for n in key)
                    out.add(
                        "variable_reference_cycle",
                        "high",
                        "confirmed",
                        "Variables reference each other in a loop: "
                        + " → ".join(f"{{{{{n}}}}}" for n in key + (key[0],))
                        + ".",
                        tuple(f"variableId={i}" for i in ids),
                        "variable",
                        ids,
                        ", ".join(key),
                    )
            elif len(path) < 25:
                walk(nxt, path + [nxt])

    for start_name in sorted(var_graph):
        walk(start_name, [start_name])

    # --- variables ---------------------------------------------------------
    for var in variables:
        vid = str(var.get("variableId", ""))
        vname = str(var.get("name", ""))
        vtype = str(var.get("type", ""))
        ev = (f"variableId={vid}", f"type={vtype}")
        if vtype == "v":
            path = _param(var, "name")
            path_s = path if isinstance(path, str) else ""
            if (
                not path_s.strip()
                or re.search(r"[\[\]\s]", path_s)
                or path_s.startswith(".")
                or ".." in path_s
            ):
                suggestion = re.sub(r"\[(\d+)\]", r".\1", path_s.strip()).strip(".")
                out.add(
                    "datalayer_variable_bad_path",
                    "high",
                    "confirmed",
                    f"dataLayer variable {vname!r} reads key {path_s!r}, which GTM cannot resolve."
                    + (f" Use {suggestion!r}." if suggestion and suggestion != path_s else ""),
                    ev + (f"key={path_s!r}",),
                    "variable",
                    (vid,),
                    vname,
                )
            if str(_param(var, "dataLayerVersion")).strip() == "1":
                out.add(
                    "datalayer_variable_version_1",
                    "medium",
                    "confirmed",
                    f"dataLayer variable {vname!r} uses Data Layer Version 1.",
                    ev,
                    "variable",
                    (vid,),
                    vname,
                )
        elif vtype == "jsm":
            code = _param(var, "javascript")
            body = code.strip() if isinstance(code, str) else ""
            if not re.match(r"^function\s*\w*\s*\(", body) or "return" not in body:
                out.add(
                    "custom_js_variable_invalid",
                    "high",
                    "confirmed",
                    f"Custom JavaScript variable {vname!r} is not `function() {{ … return … }}`.",
                    ev + (f"starts_with={body[:40]!r}",),
                    "variable",
                    (vid,),
                    vname,
                )
        elif vtype in {"smm", "remm"}:
            if not _is_true(_param(var, "setDefaultValue")):
                out.add(
                    "lookup_table_no_default",
                    "low",
                    "confirmed",
                    f"Lookup table {vname!r} returns undefined for inputs it doesn't list.",
                    ev,
                    "variable",
                    (vid,),
                    vname,
                )
        elif vtype == "c":
            value = _param(var, "value")
            if isinstance(value, str) and value != value.strip():
                out.add(
                    "variable_value_whitespace",
                    "low",
                    "confirmed",
                    f"Constant {vname!r} is {value!r}, which includes surrounding spaces.",
                    ev,
                    "variable",
                    (vid,),
                    vname,
                )
        if vname and not any(label != f"variable:{vid}" for label in all_refs.get(vname, set())):
            out.add(
                "unused_variable",
                "informational",
                "confirmed",
                f"Variable {vname!r} is not referenced by any tag, trigger or variable.",
                ev,
                "variable",
                (vid,),
                vname,
            )

    # --- triggers ----------------------------------------------------------
    grouped_trigger_ids: dict[str, list[str]] = {}
    for trigger in triggers:
        if str(trigger.get("type", "")).upper() != "TRIGGER_GROUP":
            continue
        gid = str(trigger.get("triggerId", ""))
        gname = str(trigger.get("name", ""))
        members = [
            str(v) for v in _strings(_param(trigger, "triggerIds")) if v != "TRIGGER_REFERENCE"
        ]
        for member in members:
            grouped_trigger_ids.setdefault(member, []).append(gid)
            if member not in trigger_ids and member not in BUILTIN_TRIGGER_IDS:
                out.add(
                    "trigger_group_missing_member",
                    "high",
                    "confirmed",
                    f"Trigger group {gname!r} waits for trigger {member!r}, which does not exist, "
                    "so the group can never complete.",
                    (f"triggerId={gid}", f"memberTriggerId={member}"),
                    "trigger",
                    (gid,),
                    gname,
                )
        if not members:
            out.add(
                "trigger_group_missing_member",
                "high",
                "confirmed",
                f"Trigger group {gname!r} has no member triggers.",
                (f"triggerId={gid}",),
                "trigger",
                (gid,),
                gname,
            )
    for trigger in triggers:
        if str(trigger.get("type", "")).upper() != "TIMER":
            continue
        tid = str(trigger.get("triggerId", ""))
        tname = str(trigger.get("name", ""))
        limit = trigger.get("limit")
        limit_value = limit.get("value") if isinstance(limit, Mapping) else limit
        if limit_value is None:
            limit_value = _param(trigger, "limit")
        if not str(limit_value or "").strip():
            interval = trigger.get("interval")
            interval_value = interval.get("value") if isinstance(interval, Mapping) else interval
            out.add(
                "timer_trigger_unlimited",
                "medium",
                "confirmed",
                f"Timer trigger {tname!r} fires every {interval_value or '?'} ms with no limit.",
                (f"triggerId={tid}", f"interval={interval_value}"),
                "trigger",
                (tid,),
                tname,
            )
    for trigger in triggers:
        tid = str(trigger.get("triggerId", ""))
        tname = str(trigger.get("name", ""))
        ttype = str(trigger.get("type", "")).upper()
        if ttype == "CUSTOM_EVENT":
            event_values = []
            for entry in trigger.get("customEventFilter") or []:
                if not isinstance(entry, Mapping):
                    continue
                data = _map_entry({"map": entry.get("parameter", [])})
                if data.get("arg0") == "{{_event}}":
                    event_values.append(data.get("arg1"))
            if not event_values or all(not str(v or "").strip() for v in event_values):
                out.add(
                    "custom_event_trigger_empty",
                    "high",
                    "confirmed",
                    f"Custom Event trigger {tname!r} has no event name to match.",
                    (f"triggerId={tid}",),
                    "trigger",
                    (tid,),
                    tname,
                )
            for value in event_values:
                if isinstance(value, str) and value.strip() and value != value.strip():
                    out.add(
                        "custom_event_name_whitespace",
                        "high",
                        "confirmed",
                        f"Custom Event trigger {tname!r} matches {value!r}; the spaces mean "
                        f"a dataLayer push of {value.strip()!r} won't match.",
                        (f"triggerId={tid}", f"event={value!r}"),
                        "trigger",
                        (tid,),
                        tname,
                    )
        for key in ("filter", "customEventFilter", "autoEventFilter"):
            for entry in trigger.get(key) or []:
                if not isinstance(entry, Mapping):
                    continue
                if str(entry.get("type", "")).upper() not in _REGEX_FILTER_TYPES:
                    continue
                data = _map_entry({"map": entry.get("parameter", [])})
                pattern = data.get("arg1")
                if not isinstance(pattern, str) or "{{" in pattern:
                    continue
                try:
                    re.compile(pattern)
                except re.error as exc:
                    out.add(
                        "invalid_trigger_regex",
                        "high",
                        "confirmed",
                        f"Trigger {tname!r} has an invalid regex {pattern!r} ({exc}).",
                        (f"triggerId={tid}", f"field={data.get('arg0')}", f"pattern={pattern!r}"),
                        "trigger",
                        (tid,),
                        tname,
                    )
                    continue
                if _RE2_UNSUPPORTED_RE.search(pattern):
                    out.add(
                        "trigger_regex_unsupported_syntax",
                        "medium",
                        "high-confidence",
                        f"Trigger {tname!r} regex {pattern!r} uses lookaround or backreferences, "
                        "which GTM's RE2 engine does not support.",
                        (f"triggerId={tid}", f"pattern={pattern!r}"),
                        "trigger",
                        (tid,),
                        tname,
                    )

    # --- tags --------------------------------------------------------------
    tags_using_trigger: dict[str, list[str]] = {}
    firing_tags_by_trigger: dict[str, list[Mapping[str, Any]]] = {}
    trigger_names = {str(t.get("triggerId")): str(t.get("name", "")) for t in triggers}
    trigger_names.update(BUILTIN_TRIGGER_IDS)
    history_triggers = {
        str(t.get("triggerId"))
        for t in triggers
        if str(t.get("type", "")).upper() == "HISTORY_CHANGE"
    }
    ga4_event_owners: dict[tuple[str, tuple[str, ...]], list[str]] = {}
    config_ids: dict[str, list[str]] = {}
    config_sends_page_view = False
    manual_page_view_tags: list[tuple[str, str]] = []
    consent_configured = False
    marketing_html_tags: list[tuple[str, str, str]] = []

    for tag in tags:
        if _consent_status(tag) == "NEEDED":
            consent_configured = True
        html = _param(tag, "html")
        if _CONSENT_INIT in _id_list(tag, "firingTriggerId", "firingTriggerIds"):
            consent_configured = True
        if isinstance(html, str) and re.search(r"gtag\(\s*['\"]consent['\"]", html):
            consent_configured = True

    for tag in tags:
        tag_id = str(tag.get("tagId", ""))
        name = str(tag.get("name", ""))
        tag_type = str(tag.get("type", ""))
        base_ev = (f"tagId={tag_id}", f"type={tag_type}")
        firing = _id_list(tag, "firingTriggerId", "firingTriggerIds")
        blocking = _id_list(tag, "blockingTriggerId", "blockingTriggerIds")
        paused = _is_true(tag.get("paused"))
        html = _param(tag, "html")
        for trigger_id in firing:
            firing_tags_by_trigger.setdefault(trigger_id, []).append(tag)
        firing_option = str(tag.get("tagFiringOption", "ONCE_PER_EVENT")).upper()
        repeatable = sorted(
            t for t in firing if trigger_types.get(t, "") in _REPEATABLE_TRIGGER_TYPES
        )
        event_name_raw = _param(tag, "eventName")
        if (
            not paused
            and firing_option == "ONCE_PER_LOAD"
            and repeatable
            and tag_type not in _GOOGLE_CONFIG_TYPES
            and not (_PIXEL_BASE_RE.search(html) if isinstance(html, str) else False)
            and not (isinstance(event_name_raw, str) and event_name_raw in _ONCE_NATURAL_EVENTS)
        ):
            out.add(
                "tag_fires_once_per_page",
                "medium",
                "suspected",
                f"Tag {name!r} fires once per page but its trigger(s) "
                f"{', '.join(trigger_names.get(t, t) for t in repeatable)} can fire many times.",
                base_ev + ("tagFiringOption=ONCE_PER_LOAD",),
                "tag",
                (tag_id,),
                name,
            )
        if (
            not paused
            and isinstance(html, str)
            and _PIXEL_BASE_RE.search(html)
            and repeatable
            and firing_option != "ONCE_PER_LOAD"
        ):
            out.add(
                "pixel_base_code_repeats",
                "medium",
                "high-confidence",
                f"Pixel base code in {name!r} runs on repeating trigger(s) "
                f"{', '.join(trigger_names.get(t, t) for t in repeatable)} "
                f"with firing option {firing_option}.",
                base_ev + (f"tagFiringOption={firing_option}",),
                "tag",
                (tag_id,),
                name,
            )

        if not firing:
            out.add(
                "tag_without_trigger",
                "high",
                "confirmed",
                f"Tag {name!r} has no firing trigger and cannot fire.",
                base_ev,
                "tag",
                (tag_id,),
                name,
            )
        for role, ids in (("firing", firing), ("blocking", blocking)):
            for trigger_id in ids:
                tags_using_trigger.setdefault(trigger_id, []).append(tag_id)
                if trigger_id not in trigger_ids and trigger_id not in BUILTIN_TRIGGER_IDS:
                    out.add(
                        "dangling_trigger_reference",
                        "high",
                        "confirmed",
                        f"Tag {name!r} references missing {role} trigger {trigger_id!r}.",
                        (f"tagId={tag_id}", f"{role}TriggerId={trigger_id}"),
                        "tag",
                        (tag_id,),
                        name,
                    )
        overlap = sorted(set(firing) & set(blocking))
        if overlap:
            never = set(firing) <= set(blocking)
            out.add(
                "tag_blocked_by_own_trigger",
                "high" if never else "medium",
                "confirmed",
                f"Tag {name!r} is blocked by its own firing trigger(s) {', '.join(overlap)}"
                + (" and can never fire." if never else "."),
                (f"tagId={tag_id}",) + tuple(f"triggerId={t}" for t in overlap),
                "tag",
                (tag_id,),
                name,
            )
        if paused:
            out.add(
                "paused_tag",
                "informational",
                "confirmed",
                f"Tag {name!r} is paused.",
                (f"tagId={tag_id}",),
                "tag",
                (tag_id,),
                name,
            )

        # schedule
        end = tag.get("scheduleEndMs")
        try:
            end_ms = int(end) if end not in (None, "") else None
        except (TypeError, ValueError):
            end_ms = None
        if end_ms is not None and end_ms < now:
            out.add(
                "tag_schedule_expired",
                "medium",
                "confirmed",
                f"Tag {name!r} stopped firing when its schedule ended "
                f"({time.strftime('%Y-%m-%d', time.gmtime(end_ms / 1000))}).",
                base_ev + (f"scheduleEndMs={end_ms}",),
                "tag",
                (tag_id,),
                name,
            )

        # sequencing
        for key, label in (("setupTag", "setup"), ("teardownTag", "cleanup")):
            for seq_name in _sequence_names(tag, key):
                target = tags_by_name.get(seq_name)
                if target is None:
                    out.add(
                        "sequenced_tag_missing",
                        "high",
                        "confirmed",
                        f"Tag {name!r} uses {label} tag {seq_name!r}, which does not exist.",
                        (f"tagId={tag_id}", f"{key}={seq_name}"),
                        "tag",
                        (tag_id,),
                        name,
                    )
                elif _is_true(target.get("paused")):
                    out.add(
                        "sequenced_tag_paused",
                        "medium",
                        "high-confidence",
                        f"Tag {name!r} uses paused {label} tag {seq_name!r}.",
                        (
                            f"tagId={tag_id}",
                            f"{key}={seq_name}",
                            f"pausedTagId={target.get('tagId')}",
                        ),
                        "tag",
                        (tag_id,),
                        name,
                    )

        # consent initialization misuse
        lowered = f"{name} {html if isinstance(html, str) else ''}".lower()
        if _CONSENT_INIT in firing and "consent" not in lowered and "cmp" not in name.lower():
            out.add(
                "tag_on_consent_init_trigger",
                "medium",
                "high-confidence",
                f"Tag {name!r} fires on Consent Initialization but isn't a consent tag.",
                base_ev,
                "tag",
                (tag_id,),
                name,
            )

        # Custom (community / gallery) templates must ship with the container
        if tag_type.startswith("cvt_"):
            template_id = tag_type.rsplit("_", 1)[-1]
            if template_id in templates_by_id:
                _check_template_tag(out, tag, templates_by_id[template_id])
            else:
                out.add(
                    "custom_template_missing",
                    "high",
                    "confirmed",
                    f"Tag {name!r} uses custom template {tag_type!r}, which is not in the container.",
                    base_ev,
                    "tag",
                    (tag_id,),
                    name,
                )

        # Google tag / GA4 config
        if tag_type in _GOOGLE_CONFIG_TYPES:
            raw_id = _param(tag, "tagId") or _param(tag, "measurementId")
            candidates = resolve_candidates(raw_id)
            for via, resolved in candidates:
                if resolved and not _GOOGLE_TAG_ID_RE.fullmatch(resolved):
                    _invalid_id(out, tag_id, name, via, resolved)
            if len(candidates) == 1 and candidates[0][1]:
                config_ids.setdefault(candidates[0][1].strip().upper(), []).append(tag_id)
            if not paused and history_triggers & set(firing):
                out.add(
                    "google_tag_on_history_change",
                    "medium",
                    "high-confidence",
                    f"Google tag {name!r} also fires on a History Change trigger, so single-page "
                    "route changes can send page_view twice.",
                    base_ev
                    + tuple(
                        f"historyTriggerId={t}" for t in sorted(history_triggers & set(firing))
                    ),
                    "tag",
                    (tag_id,),
                    name,
                )
            send_pv = _config_settings(tag).get("send_page_view")
            if not paused and not (
                isinstance(send_pv, (str, bool)) and str(send_pv).strip().lower() == "false"
            ):
                config_sends_page_view = True

        # GA4 event
        if tag_type == "gaawe":
            event_name = _param(tag, "eventName") or _param(tag, "event")
            if not event_name:
                out.add(
                    "ga4_event_missing_name",
                    "high",
                    "confirmed",
                    f"GA4 event tag {name!r} has no event name.",
                    base_ev,
                    "tag",
                    (tag_id,),
                    name,
                )
            elif isinstance(event_name, str):
                ga4_event_owners.setdefault((event_name, tuple(sorted(firing))), []).append(tag_id)
                if "{{" not in event_name:
                    _check_ga4_event_name(out, tag_id, name, event_name)
                    if event_name == "page_view" and not paused:
                        manual_page_view_tags.append((tag_id, name))
            raw_mid = _param(tag, "measurementIdOverride") or _param(tag, "measurementId")
            if not raw_mid or (isinstance(raw_mid, str) and not raw_mid.strip()):
                out.add(
                    "ga4_event_missing_measurement_id",
                    "high",
                    "confirmed",
                    f"GA4 event tag {name!r} has no Measurement ID.",
                    base_ev,
                    "tag",
                    (tag_id,),
                    name,
                )
            else:
                for via, resolved in resolve_candidates(raw_mid):
                    if resolved.lower() != "none" and not _GA4_ID_RE.fullmatch(resolved):
                        _invalid_id(out, tag_id, name, via, resolved)
            params = _event_parameters(tag)
            _check_ga4_parameters(out, tag_id, name, params, variables_by_name)
            reads_datalayer_ecommerce = _is_true(_param(tag, "sendEcommerceData")) or bool(
                _param(tag, "eventSettingsVariable")
            )
            if (
                isinstance(event_name, str)
                and event_name in _GA4_ECOMMERCE_EVENTS
                and not reads_datalayer_ecommerce
            ):
                present = {p for p, _ in params}
                missing = []
                if event_name in _GA4_TRANSACTION_EVENTS and "transaction_id" not in present:
                    missing.append("transaction_id")
                if event_name in _GA4_ITEMS_REQUIRED and "items" not in present:
                    missing.append("items")
                if (
                    event_name in _GA4_VALUE_EVENTS
                    and "value" in present
                    and "currency" not in present
                ):
                    missing.append("currency")
                if missing:
                    out.add(
                        "ga4_ecommerce_missing_params",
                        "high",
                        "confirmed",
                        f"GA4 {event_name!r} tag {name!r} is missing {', '.join(missing)}.",
                        base_ev + tuple(f"missing={m}" for m in missing),
                        "tag",
                        (tag_id,),
                        name,
                    )

        # Google Ads conversion
        if tag_type == "awct":
            missing_ids = [
                key
                for key in ("conversionId", "conversionLabel")
                if not str(resolve_constant(_param(tag, key)) or "").strip()
            ]
            if missing_ids:
                out.add(
                    "ads_conversion_missing_ids",
                    "high",
                    "confirmed",
                    f"Google Ads conversion tag {name!r} is missing {', '.join(missing_ids)}.",
                    base_ev + tuple(f"missing={m}" for m in missing_ids),
                    "tag",
                    (tag_id,),
                    name,
                )

        # Custom HTML
        if tag_type == "html" and isinstance(html, str):
            lowered_html = html.lower()
            if "<script" not in lowered_html and _JS_LIKE_RE.search(html):
                out.add(
                    "custom_html_missing_script_tag",
                    "high",
                    "high-confidence",
                    f"Custom HTML tag {name!r} contains JavaScript but no <script> tag, so it won't run.",
                    base_ev + (f"starts_with={html.strip()[:40]!r}",),
                    "tag",
                    (tag_id,),
                    name,
                )
            if _HARDCODED_ANALYTICS_RE.search(html):
                out.add(
                    "custom_html_hardcoded_analytics",
                    "medium",
                    "high-confidence",
                    f"Custom HTML tag {name!r} loads or configures Google Analytics directly.",
                    base_ev,
                    "tag",
                    (tag_id,),
                    name,
                )
            if _NESTED_CONTAINER_RE.search(html):
                out.add(
                    "custom_html_nested_container",
                    "medium",
                    "high-confidence",
                    f"Custom HTML tag {name!r} loads another GTM container.",
                    base_ev,
                    "tag",
                    (tag_id,),
                    name,
                )
            if "document.write" in lowered_html and not _is_true(
                _param(tag, "supportDocumentWrite")
            ):
                out.add(
                    "custom_html_document_write",
                    "medium",
                    "confirmed",
                    f"Custom HTML tag {name!r} calls document.write without 'Support document.write'.",
                    base_ev,
                    "tag",
                    (tag_id,),
                    name,
                )
            match = _MARKETING_HTML_RE.search(html)
            if match and "consent" not in name.lower():
                marketing_html_tags.append((tag_id, name, match.group(0)))
                if consent_configured and _consent_status(tag) != "NEEDED":
                    out.add(
                        "marketing_tag_without_consent_check",
                        "medium",
                        "suspected",
                        f"Marketing pixel {name!r} ({match.group(0)}) does not require any consent.",
                        base_ev
                        + (
                            f"consentStatus={_consent_status(tag)}",
                            f"vendor_signal={match.group(0)}",
                        ),
                        "tag",
                        (tag_id,),
                        name,
                    )

    # --- link / form triggers: wait for tags, validation -------------------
    for trigger in triggers:
        ttype = str(trigger.get("type", "")).upper()
        if ttype not in {"LINK_CLICK", "FORM_SUBMISSION"}:
            continue
        tid = str(trigger.get("triggerId", ""))
        tname = str(trigger.get("name", ""))
        users = [t for t in firing_tags_by_trigger.get(tid, []) if not _is_true(t.get("paused"))]
        if not users:
            continue
        if _is_true(_trigger_setting(trigger, "waitForTags")):
            timeout = _trigger_setting(trigger, "waitForTagsTimeout")
            try:
                timeout_ms = int(str(timeout).strip()) if timeout not in (None, "") else 2000
            except ValueError:
                timeout_ms = 2000
            if timeout_ms > 2000:
                out.add(
                    "wait_for_tags_timeout_long",
                    "low",
                    "confirmed",
                    f"Trigger {tname!r} holds navigation for up to {timeout_ms} ms.",
                    (f"triggerId={tid}", f"waitForTagsTimeout={timeout_ms}"),
                    "trigger",
                    (tid,),
                    tname,
                )
        else:
            fragile = [t for t in users if str(t.get("type", "")) not in _BEACON_TAG_TYPES]
            if fragile:
                names = ", ".join(repr(str(t.get("name", ""))) for t in fragile)
                out.add(
                    "click_trigger_no_wait_for_tags",
                    "medium",
                    "suspected",
                    f"{ttype.replace('_', ' ').title()} trigger {tname!r} doesn't wait for tags; "
                    f"{names} may be cut off when the page navigates.",
                    (f"triggerId={tid}",) + tuple(f"tagId={t.get('tagId')}" for t in fragile),
                    "trigger",
                    (tid,),
                    tname,
                )
        if ttype == "FORM_SUBMISSION" and not _is_true(
            _trigger_setting(trigger, "checkValidation")
        ):
            out.add(
                "form_trigger_no_validation_check",
                "medium",
                "high-confidence",
                f"Form submission trigger {tname!r} fires even when the form is invalid.",
                (f"triggerId={tid}", "checkValidation=false"),
                "trigger",
                (tid,),
                tname,
            )

    # --- custom template code & permissions ---------------------------------
    used_template_ids = {
        str(t.get("type", "")).rsplit("_", 1)[-1]
        for t in tags
        if str(t.get("type", "")).startswith("cvt_")
    }
    for template_id, template in templates_by_id.items():
        if template_id in used_template_ids:
            _check_template_code(out, template)

    # --- workspace & environments -------------------------------------------
    if str(version.get("containerVersionId", "")).strip() == "0":
        out.add(
            "export_is_workspace_draft",
            "informational",
            "high-confidence",
            "This export is a workspace draft (containerVersionId 0), not a published version.",
            ("containerVersionId=0",),
            "container",
            (),
            "",
        )
    env_list = _environment_list(environments)
    user_envs = [n for n, kind in env_list if kind not in _NON_USER_ENVIRONMENT_TYPES]
    env_names = {n for n, _ in env_list}
    if env_list:
        for var in variables:
            if var.get("type") not in {"smm", "remm"}:
                continue
            source = _param(var, "input")
            if not (isinstance(source, str) and _SINGLE_REF_RE.match(source)):
                continue
            if _SINGLE_REF_RE.match(source).group(1).strip() != "Environment Name":
                continue
            vid = str(var.get("variableId", ""))
            vname = str(var.get("name", ""))
            rows = _param(var, "map")
            keys = [str(_map_entry(r).get("key")) for r in (rows if isinstance(rows, list) else [])]
            has_default = _is_true(_param(var, "setDefaultValue"))
            default = _param(var, "defaultValue") if has_default else None
            for env in user_envs:
                if env not in keys:
                    fallback = (
                        f"falls back to the default {default!r}"
                        if has_default
                        else "returns undefined"
                    )
                    out.add(
                        "environment_not_mapped",
                        "medium",
                        "confirmed",
                        f"Lookup {vname!r} has no row for environment {env!r}, so it {fallback}.",
                        (f"variableId={vid}", f"environment={env}"),
                        "variable",
                        (vid,),
                        vname,
                    )
            for key in keys:
                if key not in env_names:
                    out.add(
                        "environment_lookup_unknown_row",
                        "low",
                        "confirmed",
                        f"Lookup {vname!r} has a row for {key!r}, which is not an environment of "
                        "this container.",
                        (f"variableId={vid}", f"row={key}"),
                        "variable",
                        (vid,),
                        vname,
                    )
    if user_envs:
        id_sources = []
        for tag in tags:
            if _is_true(tag.get("paused")):
                continue
            ttype = str(tag.get("type", ""))
            if ttype in _GOOGLE_CONFIG_TYPES:
                id_sources.append((tag, _param(tag, "tagId") or _param(tag, "measurementId")))
            elif ttype == "gaawe":
                id_sources.append(
                    (tag, _param(tag, "measurementIdOverride") or _param(tag, "measurementId"))
                )
        id_sources = [(t, v) for t, v in id_sources if isinstance(v, str) and v.strip()]
        if id_sources and not any(is_environment_aware(v) for _, v in id_sources):
            values = sorted(
                {c.strip().upper() for _, v in id_sources for _, c in resolve_candidates(v)}
            )
            ids = tuple(str(t.get("tagId", "")) for t, _ in id_sources)
            out.add(
                "measurement_id_not_environment_aware",
                "medium",
                "suspected",
                f"{len(ids)} Google/GA4 tag(s) send to {', '.join(values) or 'one ID'} in every "
                f"environment, including {', '.join(repr(e) for e in user_envs)}.",
                tuple(f"environment={e}" for e in user_envs) + tuple(f"tagId={i}" for i in ids),
                "container",
                ids,
                "",
            )

    if marketing_html_tags and not consent_configured:
        ids = tuple(t[0] for t in marketing_html_tags)
        out.add(
            "no_consent_configuration",
            "medium",
            "suspected",
            f"{len(ids)} marketing pixel(s) found but no tag in the container declares consent "
            "requirements or runs on Consent Initialization.",
            tuple(f"tagId={t[0]} ({t[1]}: {t[2]})" for t in marketing_html_tags),
            "container",
            ids,
            "",
        )

    if config_sends_page_view and manual_page_view_tags:
        for tag_id, name in manual_page_view_tags:
            out.add(
                "ga4_duplicate_page_view",
                "high",
                "high-confidence",
                f"Tag {name!r} sends page_view while the Google tag already sends page_view automatically.",
                (f"tagId={tag_id}", "google_tag.send_page_view=true (default)"),
                "tag",
                (tag_id,),
                name,
            )

    for trigger in triggers:
        trigger_id = str(trigger.get("triggerId", ""))
        if (
            trigger_id
            and trigger_id not in tags_using_trigger
            and trigger_id not in grouped_trigger_ids
            and not _is_true(trigger.get("paused"))
        ):
            out.add(
                "trigger_without_tag",
                "low",
                "confirmed",
                f"Trigger {trigger.get('name')!r} is not used by any tag.",
                (f"triggerId={trigger_id}", f"type={trigger.get('type')}"),
                "trigger",
                (trigger_id,),
                str(trigger.get("name", "")),
            )

    for (event_name, _firing), owners in ga4_event_owners.items():
        if len(owners) > 1:
            out.add(
                "duplicate_ga4_event_delivery",
                "high",
                "high-confidence",
                f"{len(owners)} GA4 event tags send {event_name!r} on the same trigger set.",
                tuple(f"tagId={item}" for item in owners),
                "tag",
                tuple(owners),
                ", ".join(tag_names.get(i, i) for i in owners),
            )
    for measurement, owners in config_ids.items():
        unique = tuple(sorted(set(owners)))
        if len(unique) > 1:
            out.add(
                "duplicate_measurement_id",
                "medium",
                "high-confidence",
                f"Measurement ID {measurement!r} is configured by {len(unique)} Google tags.",
                tuple(f"tagId={item}" for item in unique),
                "tag",
                unique,
                ", ".join(tag_names.get(i, i) for i in unique),
            )

    rank = {sev: i for i, sev in enumerate(SEVERITY_ORDER)}
    return sorted(out.findings, key=lambda f: (rank.get(f.severity, 99), f.category, f.code))


def _trigger_setting(trigger: Mapping[str, Any], key: str) -> Any:
    """Trigger options are exported as top-level ``{"type":..,"value":..}``."""
    value = trigger.get(key)
    if isinstance(value, Mapping):
        return value.get("value")
    if value is not None:
        return value
    return _param(trigger, key)


def _environment_list(environments: Any) -> list[tuple[str, str]]:
    """Normalise environments to (name, type); type is lowercase GTM type."""
    if environments is None:
        return []
    if isinstance(environments, Mapping):
        environments = environments.get("environment", environments.get("environments", []))
    result = []
    for item in environments if isinstance(environments, list) else []:
        if isinstance(item, str):
            result.append((item, "user"))
        elif isinstance(item, Mapping) and isinstance(item.get("name"), str):
            result.append((item["name"], str(item.get("type", "user")).lower()))
    return result


def _template_sections(template: Mapping[str, Any]) -> dict[str, str]:
    data = template.get("templateData")
    if not isinstance(data, str):
        return {}
    parts = _TEMPLATE_SECTION_RE.split(data)
    # parts = [preamble, NAME, body, NAME, body, ...]
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}


def _template_parameters(template: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    raw = _template_sections(template).get("TEMPLATE_PARAMETERS")
    if raw is None:
        return None
    try:
        params = json.loads(raw) if raw else []
    except json.JSONDecodeError:
        return None
    flat: list[Mapping[str, Any]] = []

    def visit(items: Any, conditional: bool) -> None:
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, Mapping):
                continue
            cond = conditional or bool(item.get("enablingConditions"))
            if item.get("type") != "GROUP" and isinstance(item.get("name"), str):
                flat.append({**item, "_conditional": cond})
            visit(item.get("subParams"), cond)

    visit(params, False)
    return flat


def _check_template_tag(
    out: _Collector, tag: Mapping[str, Any], template: Mapping[str, Any]
) -> None:
    declared = _template_parameters(template)
    if declared is None:
        return
    tag_id = str(tag.get("tagId", ""))
    name = str(tag.get("name", ""))
    template_name = str(template.get("name", template.get("templateId", "")))
    values = {
        str(e.get("key")): e.get("value", e.get("list", e.get("map")))
        for e in _raw_param_entries(tag)
    }
    declared_names = {str(p["name"]) for p in declared}
    for param in declared:
        validators = param.get("valueValidators") or []
        required = any(isinstance(v, Mapping) and v.get("type") == "NON_EMPTY" for v in validators)
        if not required or param.get("_conditional") or param.get("type") == "LABEL":
            continue
        value = values.get(str(param["name"]), param.get("defaultValue"))
        if value in (None, "", []):
            label = param.get("displayName") or param["name"]
            out.add(
                "custom_template_required_param_missing",
                "high",
                "confirmed",
                f"Tag {name!r} leaves required field {label!r} of template {template_name!r} empty.",
                (f"tagId={tag_id}", f"templateParameter={param['name']}"),
                "tag",
                (tag_id,),
                name,
            )
    for key in sorted(values):
        if key not in declared_names:
            out.add(
                "custom_template_unknown_param",
                "low",
                "confirmed",
                f"Tag {name!r} sets {key!r}, which template {template_name!r} no longer defines.",
                (f"tagId={tag_id}", f"parameter={key}"),
                "tag",
                (tag_id,),
                name,
            )


def _check_template_code(out: _Collector, template: Mapping[str, Any]) -> None:
    sections = _template_sections(template)
    template_id = str(template.get("templateId", ""))
    template_name = str(template.get("name", template_id))
    code = sections.get("SANDBOXED_JS_FOR_WEB_TEMPLATE")
    if code is not None and "gtmOnSuccess" not in code:
        out.add(
            "custom_template_no_success_callback",
            "medium",
            "confirmed",
            f"Template {template_name!r} never calls data.gtmOnSuccess().",
            (f"templateId={template_id}",),
            "template",
            (template_id,),
            template_name,
        )
    raw = sections.get("WEB_PERMISSIONS")
    if not raw:
        return
    try:
        permissions = json.loads(raw)
    except json.JSONDecodeError:
        return
    for entry in permissions if isinstance(permissions, list) else []:
        instance = entry.get("instance", {}) if isinstance(entry, Mapping) else {}
        key = instance.get("key", {}) if isinstance(instance, Mapping) else {}
        public_id = key.get("publicId") if isinstance(key, Mapping) else None
        if public_id not in _BROAD_PERMISSIONS:
            continue
        for param in instance.get("param", []) or []:
            if not isinstance(param, Mapping) or param.get("key") != "allowedUrls":
                continue
            if "any" in set(_strings(param.get("value"))):
                out.add(
                    "custom_template_broad_permissions",
                    "low",
                    "confirmed",
                    f"Template {template_name!r} may {public_id.replace('_', ' ')} to any URL.",
                    (f"templateId={template_id}", f"permission={public_id}", "allowedUrls=any"),
                    "template",
                    (template_id,),
                    template_name,
                )


def _closest(ref: str, candidates: list[str]) -> str | None:
    import difflib

    matches = difflib.get_close_matches(ref, candidates, n=1, cutoff=0.8)
    return matches[0] if matches else None


def _invalid_id(out: _Collector, tag_id: str, name: str, source: str, resolved: str) -> None:
    via = f" ({source})" if source else ""
    note = ""
    if resolved.strip().upper().startswith("UA-"):
        note = " This is a Universal Analytics ID; UA no longer processes data."
    elif resolved != resolved.strip() or resolved != resolved.upper():
        note = f" It should probably be {resolved.strip().upper()!r}."
    out.add(
        "invalid_measurement_id",
        "high",
        "confirmed",
        f"Tag {name!r} uses malformed ID {resolved!r}{via}.{note}",
        (f"tagId={tag_id}", f"value={resolved!r}") + ((f"source={source}",) if source else ()),
        "tag",
        (tag_id,),
        name,
    )


def _check_ga4_event_name(out: _Collector, tag_id: str, name: str, event: str) -> None:
    ev = (f"tagId={tag_id}", f"eventName={event!r}")
    if not _GA4_NAME_RE.fullmatch(event):
        suggestion = re.sub(r"[^a-z0-9]+", "_", event.strip().lower()).strip("_")
        out.add(
            "ga4_event_name_invalid",
            "high",
            "confirmed",
            f"GA4 event name {event!r} on tag {name!r} breaks GA4 naming rules"
            + (
                f"; try {suggestion!r}."
                if suggestion and _GA4_NAME_RE.fullmatch(suggestion)
                else "."
            ),
            ev,
            "tag",
            (tag_id,),
            name,
        )
        return
    if event in _GA4_RESERVED_EVENTS or event.lower().startswith(_GA4_RESERVED_PREFIXES):
        out.add(
            "ga4_event_name_reserved",
            "high",
            "confirmed",
            f"GA4 event name {event!r} on tag {name!r} is reserved by GA4.",
            ev,
            "tag",
            (tag_id,),
            name,
        )
        return
    if event != event.lower():
        out.add(
            "ga4_event_name_case",
            "low",
            "confirmed",
            f"GA4 event name {event!r} on tag {name!r} has capitals; GA4 treats it as a different "
            f"event from {event.lower()!r}.",
            ev,
            "tag",
            (tag_id,),
            name,
        )


def _check_ga4_parameters(
    out: _Collector,
    tag_id: str,
    name: str,
    params: list[tuple[str, Any]],
    variables_by_name: Mapping[str, Mapping[str, Any]],
) -> None:
    if len(params) > _GA4_MAX_EVENT_PARAMS:
        out.add(
            "ga4_too_many_parameters",
            "medium",
            "confirmed",
            f"GA4 tag {name!r} sends {len(params)} parameters (limit {_GA4_MAX_EVENT_PARAMS}).",
            (f"tagId={tag_id}", f"count={len(params)}"),
            "tag",
            (tag_id,),
            name,
        )
    for param_name, value in params:
        ev = (f"tagId={tag_id}", f"parameter={param_name!r}")
        if "{{" not in param_name:
            if not _GA4_NAME_RE.fullmatch(param_name):
                out.add(
                    "ga4_parameter_name_invalid",
                    "high",
                    "confirmed",
                    f"GA4 parameter {param_name!r} on tag {name!r} breaks GA4 naming rules.",
                    ev,
                    "tag",
                    (tag_id,),
                    name,
                )
            elif param_name.lower().startswith(_GA4_RESERVED_PREFIXES):
                out.add(
                    "ga4_parameter_name_reserved",
                    "high",
                    "confirmed",
                    f"GA4 parameter {param_name!r} on tag {name!r} uses a reserved prefix.",
                    ev,
                    "tag",
                    (tag_id,),
                    name,
                )
        reasons = []
        if _PII_NAME_RE.search(f"_{param_name}_"):
            reasons.append(f"parameter name {param_name!r}")
        for ref in _refs_in(value):
            var = variables_by_name.get(ref)
            source = _param(var, "name") if var is not None else None
            if _PII_NAME_RE.search(f"_{ref}_") or (
                isinstance(source, str) and _PII_NAME_RE.search(f"_{source}_")
            ):
                reasons.append(f"value {{{{{ref}}}}}")
        if isinstance(value, str) and _EMAIL_RE.search(value):
            reasons.append("literal email address in value")
        if reasons:
            out.add(
                "pii_in_ga4_parameter",
                "high",
                "suspected",
                f"GA4 tag {name!r} may send personal data: {'; '.join(reasons)}.",
                ev,
                "tag",
                (tag_id,),
                name,
            )
