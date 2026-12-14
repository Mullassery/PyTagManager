"""Tracking-data accuracy: do the values a page *shows* match the values its
dataLayer *sends*?

GTM Preview shows that `view_item` fired; it does not show that the event
said price 10 while the page said 12, or sent the wrong SKU. This module
reads the visible values from the rendered page with QuillSift (an LLM
extraction validated against a JSON Schema) and compares them with the
latest dataLayer push carrying each field.

Optional: needs `pip install pytagmanager[quillsift]` and a model (OpenAI-
compatible or a local Ollama). Nothing else in PyTagManager imports
QuillSift. Pass `cache=` (a directory) so repeat audits only call the model
for pages whose text changed.

Privacy: the page's visible text is sent to the configured model. For
logged-in or checkout pages, prefer a local model (`provider="ollama"`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class DataField:
    """One value to check: where the dataLayer carries it and what to read
    from the page."""

    name: str
    datalayer_path: str  # dotted, list indexes as numbers: "ecommerce.items.0.price"
    description: str  # what the model reads from the page
    kind: str = "string"  # "number", "currency", "id", "name" or "string"


# GA4 ecommerce (view_item / add_to_cart / purchase): the first item and the
# event totals, which is what a product or checkout page shows.
GA4_ECOMMERCE_FIELDS: tuple[DataField, ...] = (
    DataField(
        "currency",
        "ecommerce.currency",
        "ISO 4217 code of the currency the price is shown in (e.g. USD, EUR)",
        "currency",
    ),
    DataField(
        "value",
        "ecommerce.value",
        "the total amount shown for this view or order (price times quantity, or the order total)",
        "number",
    ),
    DataField(
        "item_id",
        "ecommerce.items.0.item_id",
        "the product SKU or ID shown on the page",
        "id",
    ),
    DataField(
        "item_name",
        "ecommerce.items.0.item_name",
        "the product name shown on the page",
        "name",
    ),
    DataField(
        "price",
        "ecommerce.items.0.price",
        "the unit price shown on the page, as a number",
        "number",
    ),
)

_MISSING = object()


@dataclass(frozen=True)
class FieldCheck:
    name: str
    datalayer_path: str
    # "match", "mismatch", "not_on_page" (tracked, but the page does not show
    # it) or "not_tracked" (the page shows it, the dataLayer does not send it)
    status: str
    datalayer_value: Any = None
    page_value: Any = None
    explanation: str = ""


@dataclass(frozen=True)
class DataCheckResult:
    url: str
    # The `event` of the dataLayer push the tracked values came from, if any.
    event: str | None
    checks: tuple[FieldCheck, ...]
    # QuillSift's provenance for the page values (model, schema hash,
    # extraction id, whether the stored result was reused).
    extraction: Mapping[str, Any] | None = field(default=None)

    @property
    def mismatches(self) -> tuple[FieldCheck, ...]:
        return tuple(c for c in self.checks if c.status == "mismatch")

    @property
    def ok(self) -> bool:
        return not self.mismatches

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _step(value: Any, key: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, _MISSING)
    if isinstance(value, Sequence) and not isinstance(value, str) and key.isdigit():
        index = int(key)
        return value[index] if index < len(value) else _MISSING
    return _MISSING


def datalayer_value(data_layer: Sequence[Any] | None, path: str) -> tuple[Any, str | None]:
    """The value at `path` in the latest dataLayer push that has it (pushes
    are applied in order, so the last one wins), and that push's `event`.
    Returns `(_MISSING, None)` when no push has it; a push setting it to
    null (GA4's `{"ecommerce": null}` reset) counts as not sent."""
    for push in reversed(list(data_layer or [])):
        if not isinstance(push, Mapping):
            continue  # gtag() arguments objects and other non-dict pushes
        value: Any = push
        for key in path.split("."):
            value = _step(value, key)
            if value is _MISSING or value is None:
                break
        if value is _MISSING:
            continue
        if value is None:
            return _MISSING, None
        event = push.get("event")
        return value, event if isinstance(event, str) else None
    return _MISSING, None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[^\d.,-]", "", value).replace(",", "")
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value)).strip().casefold()


def values_match(kind: str, tracked: Any, shown: Any) -> bool:
    """Whether a tracked and a shown value agree, by field kind: numbers
    within a cent (or 0.5% for large values), currency codes ignoring case,
    names when either contains the other, everything else as normalized
    text."""
    if kind == "number":
        a, b = _number(tracked), _number(shown)
        if a is None or b is None:
            return False
        return abs(a - b) <= max(0.01, 0.005 * max(abs(a), abs(b)))
    if kind == "name":
        a, b = _text(tracked), _text(shown)
        return bool(a and b) and (a == b or a in b or b in a)
    return _text(tracked) == _text(shown)


def compare(
    fields: Sequence[DataField],
    data_layer: Sequence[Any] | None,
    page_values: Mapping[str, Any],
) -> tuple[tuple[FieldCheck, ...], str | None]:
    """Compares `page_values` (field name -> value shown, None when not
    shown) with the dataLayer. Fields neither tracked nor shown are left
    out. Returns the checks and the event the tracked values came from."""
    checks: list[FieldCheck] = []
    event: str | None = None
    for f in fields:
        tracked, push_event = datalayer_value(data_layer, f.datalayer_path)
        shown = page_values.get(f.name)
        is_tracked = tracked is not _MISSING
        if is_tracked and event is None:
            event = push_event
        if not is_tracked and shown is None:
            continue
        if is_tracked and shown is None:
            checks.append(
                FieldCheck(
                    f.name,
                    f.datalayer_path,
                    "not_on_page",
                    datalayer_value=tracked,
                    explanation=f"The dataLayer sends {f.name} = {tracked!r}; "
                    "the page does not visibly show it, so it could not be checked.",
                )
            )
        elif not is_tracked:
            checks.append(
                FieldCheck(
                    f.name,
                    f.datalayer_path,
                    "not_tracked",
                    page_value=shown,
                    explanation=f"The page shows {f.name} {shown!r}, but no dataLayer push "
                    f"sends {f.datalayer_path}.",
                )
            )
        elif values_match(f.kind, tracked, shown):
            checks.append(FieldCheck(f.name, f.datalayer_path, "match", tracked, shown))
        else:
            checks.append(
                FieldCheck(
                    f.name,
                    f.datalayer_path,
                    "mismatch",
                    tracked,
                    shown,
                    explanation=f"The dataLayer sends {f.name} = {tracked!r}, "
                    f"but the page shows {shown!r}.",
                )
            )
    return tuple(checks), event


def page_schema(fields: Sequence[DataField]) -> dict[str, Any]:
    """The JSON Schema QuillSift extracts the page values with."""
    json_type = {"number": "number"}
    return {
        "type": "object",
        "properties": {
            f.name: {
                "type": [json_type.get(f.kind, "string"), "null"],
                "description": f"{f.description}; null when the page does not show it",
            }
            for f in fields
        },
        "required": [f.name for f in fields],
        "additionalProperties": False,
    }


def _quillsift():
    try:
        import quillsift
    except ImportError as exc:
        raise RuntimeError(
            "The tracking-data check uses QuillSift. Install it with "
            "`pip install pytagmanager[quillsift]`."
        ) from exc
    if not hasattr(quillsift, "extract_html"):
        raise RuntimeError(
            "The tracking-data check needs QuillSift with extract_html; upgrade it with "
            "`pip install -U pytagmanager[quillsift]`."
        )
    return quillsift


def check_page_data(
    html: str,
    url: str,
    data_layer: Sequence[Any] | None,
    *,
    model: str,
    fields: Sequence[DataField] = GA4_ECOMMERCE_FIELDS,
    provider: str = "openai",
    base_url: str | None = None,
    api_key_env: str = "OPENAI_API_KEY",
    allow_private: bool = False,
    cache: str | os.PathLike[str] | None = None,
    content: str = "full",
    temperature: float = 0.0,
) -> DataCheckResult:
    """Checks the tracked values in `data_layer` (the `window.dataLayer`
    array, e.g. `sniff_page(url).data_layer`) against the values shown in
    `html` (the rendered page at `url`).

    Fields the dataLayer does not send and the page does not show are left
    out, so a page without ecommerce data yields no checks. `content="full"`
    reads the whole page (prices often sit outside the main article).

    Raises `RuntimeError` when QuillSift is not installed, and QuillSift's
    errors (`ValueError`, `PermissionError`, `RuntimeError`) when extraction
    fails.
    """
    quillsift = _quillsift()
    kwargs: dict[str, Any] = dict(
        page_url=url,
        provider=provider,
        base_url=base_url,
        model=model,
        api_key_env=api_key_env,
        allow_private=allow_private,
        content=content,
        temperature=temperature,
        provenance=True,
    )
    if cache is not None:
        kwargs["cache"] = os.fspath(cache)
    result = quillsift.extract_html(html, page_schema(fields), **kwargs)
    checks, event = compare(fields, data_layer, result["data"])
    return DataCheckResult(
        url=url,
        event=event,
        checks=checks,
        extraction=result.get("provenance", {}).get("llm"),
    )
