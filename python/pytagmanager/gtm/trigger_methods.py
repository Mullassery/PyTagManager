"""How each tag in a web GTM container is triggered, and how fragile that is.

Tagging is done in several ways, and the report names them:

* **Page load**: Page View, DOM Ready, Window Loaded, Initialization.
* **dataLayer event**: Custom Event triggers on events the site pushes.
  The most robust method: the site decides what happened.
* **Button / element click (DOM)**: Click - All Elements, matched on a CSS
  selector, a class, an id, the element's text or a data attribute.
* **Link click**, **element visibility**, **form submission**, **scroll
  depth**, **timer**, **history change** (single-page apps), **video**.

Bindings and their fragility:

* `trigger.css_fragile` (medium): position-based selectors (`nth-child`),
  long descendant chains or generated class names (`css-1x2y3z`, `sc-...`,
  `jsx-...`): any redesign or rebuild breaks the trigger silently.
* `trigger.text_match` (low): matched on the element's text; copy edits and
  translations break it.
* `trigger.class_match` (low): matched on styling classes.
* `trigger.div_target` (low): targets `div`/`span` elements; a click on a
  child element may not match, and the element is not a real button.
* `trigger.all_clicks` (medium): fires on every click with no condition.
* `trigger.dom_ecommerce` (medium): an ecommerce event (purchase,
  add_to_cart, ...) fired from a click, visibility or form trigger instead of
  a dataLayer event: its values are scraped from the page.
* `trigger.dom_scraped_variable` (medium): a variable reads its value from
  the page (DOM Element variable, or custom JavaScript querying the DOM).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

METHODS = {
    "PAGEVIEW": "Page load",
    "DOM_READY": "Page load",
    "WINDOW_LOADED": "Page load",
    "INIT": "Page load",
    "CONSENT_INIT": "Page load",
    "CUSTOM_EVENT": "dataLayer event",
    "CLICK": "Button / element click (DOM)",
    "LINK_CLICK": "Link click",
    "ELEMENT_VISIBILITY": "Element visibility",
    "FORM_SUBMISSION": "Form submission",
    "SCROLL_DEPTH": "Scroll depth",
    "TIMER": "Timer",
    "HISTORY_CHANGE": "History change (SPA)",
    "YOU_TUBE_VIDEO": "Video",
    "JS_ERROR": "JavaScript error",
    "TRIGGER_GROUP": "Trigger group",
}
_ECOMMERCE = {
    "purchase",
    "add_to_cart",
    "remove_from_cart",
    "begin_checkout",
    "add_payment_info",
    "add_shipping_info",
    "view_item",
    "view_cart",
    "refund",
    "generate_lead",
    "sign_up",
}
_GENERATED_CLASS = re.compile(
    r"(^|[.\s])(css-[a-z0-9]{4,}|sc-[A-Za-z]{4,}|jsx-\d+|[A-Za-z]+__[A-Za-z0-9_-]*_{1,2}[A-Za-z0-9]{5,}|_[a-z0-9]{5,8})\b"
)


def _params(item: Mapping[str, Any]) -> dict[str, Any]:
    return {p.get("key"): p.get("value", p.get("list")) for p in item.get("parameter") or []}


def _conditions(trigger: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """(variable, operator, value) of the trigger's filters."""
    out = []
    for key in ("filter", "autoEventFilter", "customEventFilter"):
        for f in trigger.get(key) or []:
            p = {x.get("key"): x.get("value", "") for x in f.get("parameter") or []}
            out.append((str(p.get("arg0", "")), str(f.get("type", "")), str(p.get("arg1", ""))))
    return out


def _bindings(trigger: Mapping[str, Any]) -> list[str]:
    """What a click / visibility trigger matches on."""
    found = []
    params = _params(trigger)
    selector = ""
    if trigger.get("type") == "ELEMENT_VISIBILITY":
        method = str(params.get("selectorType", ""))
        selector = str(params.get("elementSelector") or params.get("elementId") or "")
        found.append("id" if method == "ID" else "CSS selector")
    for var, op, value in _conditions(trigger):
        if "Click Classes" in var:
            found.append("class")
        elif "Click ID" in var:
            found.append("id")
        elif "Click Text" in var:
            found.append("text")
        elif "Click URL" in var:
            found.append("link URL")
        elif "Click Element" in var or op == "CSS_SELECTOR":
            found.append("CSS selector")
            selector = value
        if "[data-" in value:
            found.append("data attribute")
    if selector and re.search(r"(^|[\s>+~,])(div|span)\b", selector):
        found.append("div/span")
    return sorted(set(found))


def _selector_fragile(value: str) -> str | None:
    if re.search(r":nth-(child|of-type)", value):
        return "position-based (nth-child)"
    if value.count(" ") + value.count(">") >= 4:
        return "long descendant chain"
    if _GENERATED_CLASS.search(value):
        return "generated class name"
    return None


def classify(export: Mapping[str, Any]) -> dict[str, Any]:
    """{"methods": [{method, tags, bindings}], "tags": [...], "findings": [...]}."""
    version = export.get("containerVersion") or export
    triggers = {t.get("triggerId"): t for t in version.get("trigger") or []}
    variables = version.get("variable") or []
    findings: list[dict[str, Any]] = []

    def add(rule, severity, message, fix, evidence):
        findings.append(
            {
                "rule": rule,
                "severity": severity,
                "message": message,
                "fix": fix,
                "evidence": evidence,
            }
        )

    tags = []
    for tag in version.get("tag") or []:
        if tag.get("paused"):
            continue
        params = _params(tag)
        event = str(params.get("eventName") or "")
        firing = [triggers[t] for t in tag.get("firingTriggerId") or [] if t in triggers]
        builtin = [
            t for t in tag.get("firingTriggerId") or [] if t not in triggers
        ]  # 2147479553 = All Pages
        methods = sorted(
            {METHODS.get(t.get("type", ""), t.get("type", "other")) for t in firing}
            | ({"Page load"} if builtin else set())
        )
        bindings = sorted({b for t in firing for b in _bindings(t)})
        tags.append(
            {
                "tag": tag.get("name"),
                "type": tag.get("type"),
                "event": event or None,
                "methods": methods,
                "bindings": bindings,
            }
        )
        dom = [
            t
            for t in firing
            if t.get("type") in ("CLICK", "LINK_CLICK", "ELEMENT_VISIBILITY", "FORM_SUBMISSION")
        ]
        if event in _ECOMMERCE and dom:
            add(
                "trigger.dom_ecommerce",
                "medium",
                f"Tag '{tag.get('name')}' sends '{event}' from a {METHODS[dom[0]['type']].lower()} trigger, not a "
                "dataLayer event: its values are read from the page, and break when the page changes.",
                f"Have the site push '{event}' with its ecommerce object, and trigger on that Custom Event.",
                {"tag": tag.get("name"), "event": event, "trigger": dom[0].get("name")},
            )

    for t in triggers.values():
        name = t.get("name")
        kind = t.get("type", "")
        conds = _conditions(t)
        if kind == "CLICK" and not conds:
            add(
                "trigger.all_clicks",
                "medium",
                f"Trigger '{name}' fires on every click on the page.",
                "Add a condition (a data attribute on the elements that matter).",
                {"trigger": name},
            )
        for var, op, value in conds:
            reason = (
                _selector_fragile(value)
                if (op == "CSS_SELECTOR" or "Click Element" in var or "Click Classes" in var)
                else None
            )
            if reason:
                add(
                    "trigger.css_fragile",
                    "medium",
                    f"Trigger '{name}' matches '{value[:80]}' ({reason}): a redesign or rebuild breaks it without notice.",
                    "Add a data attribute (data-gtm=...) to the element and match on it.",
                    {"trigger": name, "selector": value, "reason": reason},
                )
            elif "Click Text" in var:
                add(
                    "trigger.text_match",
                    "low",
                    f"Trigger '{name}' matches the clicked text '{value[:40]}': copy edits and translations break it.",
                    "Match on a data attribute or id instead.",
                    {"trigger": name, "text": value},
                )
            elif "Click Classes" in var:
                add(
                    "trigger.class_match",
                    "low",
                    f"Trigger '{name}' matches the styling class '{value[:40]}'.",
                    "Match on a data attribute: classes change with the design.",
                    {"trigger": name, "class": value},
                )
        if "div/span" in _bindings(t):
            add(
                "trigger.div_target",
                "low",
                f"Trigger '{name}' targets div/span elements: a click on a child may not match, and the element is "
                "not a real button.",
                "Use 'matches CSS selector' with a descendant selector (e.g. '[data-gtm=x], [data-gtm=x] *'), or "
                "make the element a button.",
                {"trigger": name},
            )

    for v in variables:
        p = _params(v)
        if v.get("type") == "d":
            add(
                "trigger.dom_scraped_variable",
                "medium",
                f"Variable '{v.get('name')}' reads its value from the page (DOM Element).",
                "Push the value to the dataLayer and use a Data Layer variable.",
                {"variable": v.get("name")},
            )
        elif v.get("type") == "jsm" and re.search(
            r"document\.(querySelector|getElement)", str(p.get("javascript", ""))
        ):
            add(
                "trigger.dom_scraped_variable",
                "medium",
                f"Variable '{v.get('name')}' runs JavaScript that reads the page's DOM.",
                "Push the value to the dataLayer and use a Data Layer variable.",
                {"variable": v.get("name")},
            )

    methods: dict[str, dict[str, Any]] = {}
    for t in tags:
        for m in t["methods"] or ["no trigger"]:
            row = methods.setdefault(m, {"method": m, "tags": 0, "bindings": set()})
            row["tags"] += 1
            row["bindings"].update(
                t["bindings"] if m not in ("Page load", "dataLayer event") else []
            )
    return {
        "methods": [
            {**r, "bindings": sorted(r["bindings"])}
            for r in sorted(methods.values(), key=lambda r: -r["tags"])
        ],
        "tags": tags,
        "findings": findings,
    }
