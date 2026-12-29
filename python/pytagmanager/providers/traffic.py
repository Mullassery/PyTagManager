"""Which providers a page's browser traffic belongs to, and whether the data
arrived."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from pytagmanager.providers.base import BEACON, ProviderMatch
from pytagmanager.providers.registry import ProviderRegistry


def was_lost(failure: str | None) -> bool:
    """A `requestfailed` reason that means the data did not arrive. Browsers
    also report a request as aborted after it was answered with 204 or when
    it was sent while leaving the page."""
    return "ERR_ABORTED" not in (failure or "")


class ProviderTraffic:
    """Fed from Playwright's `request`, `response` and `requestfailed` page
    events."""

    def __init__(self, registry: ProviderRegistry) -> None:
        self._registry = registry
        self._matches: dict[Any, tuple[ProviderMatch, ...]] = {}

    def requested(self, request: Any) -> None:
        try:
            body = request.post_data
        except Exception:  # a binary body
            body = None
        if found := self._registry.match(request.url, body):
            self._matches[request] = found

    def responded(self, response: Any) -> None:
        if response.status >= 400:
            self._mark_failed(response.request)

    def failed(self, request: Any) -> None:
        if was_lost(request.failure):
            self._mark_failed(request)

    def _mark_failed(self, request: Any) -> None:
        if request in self._matches:
            self._matches[request] = tuple(replace(m, failed=True) for m in self._matches[request])

    @property
    def matches(self) -> tuple[ProviderMatch, ...]:
        """One entry per provider, role and account; marked failed only when
        every such request failed."""
        seen: dict[tuple, ProviderMatch] = {}
        for m in (m for found in self._matches.values() for m in found):
            key = (m.provider.id, m.role, m.account_ids)
            if key not in seen or (seen[key].failed and not m.failed):
                seen[key] = m
        return tuple(sorted(seen.values(), key=lambda m: (m.provider.name.lower(), m.role)))


def summarize(matches: Iterable[ProviderMatch]) -> list[dict[str, Any]]:
    """One row per provider over any number of pages: the accounts seen, and
    whether data was sent, was lost, or only code was loaded."""
    rows: dict[str, dict[str, Any]] = {}
    for m in matches:
        row = rows.setdefault(
            m.provider.id,
            {
                "id": m.provider.id,
                "name": m.provider.name,
                "category": m.provider.category,
                "accounts": set(),
                "sent_data": False,
                "requests_failed": False,
                "confidence": m.confidence,
                "evidence": m.evidence,
            },
        )
        row["accounts"].update(m.account_ids)
        row["sent_data"] |= m.role == BEACON and not m.failed
        row["requests_failed"] |= m.failed
    return [
        {**row, "accounts": sorted(row["accounts"])}
        for row in sorted(rows.values(), key=lambda r: r["name"].lower())
    ]
