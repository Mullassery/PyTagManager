"""The registry every scanner asks. Built-in providers are registered on
import; a site adds its own with `register()` or a JSON file
(`load_providers()`, `pytagmanager --providers FILE`)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from pytagmanager.providers.base import (
    BEACON,
    CONFIDENCE_LEVELS,
    MartechProvider,
    PageMatch,
    ProviderMatch,
    Rule,
    endpoint,
    on_host,
)
from pytagmanager.providers.request import TrackingRequest

_PURPOSES = ("analytics", "advertising", "personalization")
_FIELDS = {
    "id",
    "name",
    "category",
    "version",
    "purpose",
    "vendor",
    "hosts",
    "scripts",
    "inline",
    "endpoints",
    "id_fields",
    "event_fields",
}


class ProviderRegistry:
    def __init__(self, providers: Iterable[MartechProvider] = ()) -> None:
        self._providers: dict[str, MartechProvider] = {}
        self._patterns: dict[str, re.Pattern[str]] = {}
        for provider in providers:
            self.register(provider)

    def __iter__(self) -> Iterator[MartechProvider]:
        return iter(tuple(self._providers.values()))

    def __len__(self) -> int:
        return len(self._providers)

    def register(self, provider: MartechProvider, *, replace: bool = False) -> None:
        if provider.id in self._providers and not replace:
            raise ValueError(f"provider {provider.id!r} is already registered")
        self._providers[provider.id] = provider
        self._patterns.clear()

    def unregister(self, provider_id: str) -> None:
        del self._providers[provider_id]
        self._patterns.clear()

    def get(self, provider_id: str) -> MartechProvider:
        return self._providers[provider_id]

    def match(self, url: str, body: str | None = None) -> tuple[ProviderMatch, ...]:
        """Every provider one request belongs to: a request can serve
        several (one Edge call for Analytics and Target)."""
        request = TrackingRequest(url, body)
        if not request.host:
            return ()
        return tuple(m for p in self if (m := p.match(request)) is not None)

    def beacons(self, url: str, body: str | None = None) -> tuple[ProviderMatch, ...]:
        """The providers a request sends data to; loading code is not that."""
        return tuple(m for m in self.match(url, body) if m.role == BEACON)

    def match_page(
        self, sources: Sequence[str], inline_scripts: Sequence[str]
    ) -> Iterator[PageMatch]:
        for provider in self:
            yield from provider.match_page(sources, inline_scripts)

    def advertising(self, url: str) -> bool:
        """The request reaches an advertising vendor's collecting host: it
        carries data, or loads the vendor's code from that same host."""
        host = TrackingRequest(url).host
        return any(
            m.provider.purpose == "advertising"
            and (
                m.role == BEACON
                or any(r.host and on_host(host, (r.host,)) for r in m.provider.beacons)
            )
            for m in self.match(url)
        )

    def html_pattern(self, name: str) -> re.Pattern[str]:
        """One pattern for a marker field (`html_markers` or `base_code`) of
        every provider, for searching GTM Custom HTML tags."""
        if name not in self._patterns:
            markers = [m for p in self for m in getattr(p, name)]
            self._patterns[name] = re.compile("|".join(markers) or "(?!)", re.IGNORECASE)
        return self._patterns[name]


def _strings(item: Mapping[str, Any], name: str, where: str) -> tuple[str, ...]:
    value = item.get(name, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{where}.{name} must be a list of non-empty strings")
    return tuple(value)


def _rules(item: Mapping[str, Any], name: str, where: str) -> tuple[Rule, ...]:
    rules = []
    for pattern in _strings(item, name, where):
        try:
            rules.append(Rule(pattern))
        except re.error as exc:
            raise ValueError(f"{where}.{name}: invalid pattern {pattern!r}: {exc}") from exc
    return tuple(rules)


def _endpoints(item: Mapping[str, Any], where: str) -> tuple[Rule, ...]:
    rules = []
    if not isinstance(item.get("endpoints", []), list):
        raise ValueError(f"{where}.endpoints must be a list")
    for raw in item.get("endpoints", []):
        if (
            not isinstance(raw, Mapping)
            or set(raw) - {"host", "path", "confidence"}
            or not isinstance(raw.get("host"), str)
            or not raw["host"]
            or not isinstance(raw.get("path", ""), str)
            or raw.get("confidence", "high") not in CONFIDENCE_LEVELS
        ):
            raise ValueError(
                f"{where}.endpoints entries need a host, and may have a path and a confidence "
                f"({', '.join(CONFIDENCE_LEVELS)})"
            )
        try:
            rules.append(
                endpoint(raw["host"].lower(), raw.get("path", ""), raw.get("confidence", "high"))
            )
        except re.error as exc:
            raise ValueError(f"{where}.endpoints: invalid path {raw['path']!r}: {exc}") from exc
    return tuple(rules)


def load_providers(data: Mapping[str, Any] | str | Path) -> tuple[MartechProvider, ...]:
    """Read provider definitions: `{"providers": [{"id", "name", "category",
    ...}]}` as a mapping, a JSON string or a path. See docs/PROVIDERS.md."""
    if isinstance(data, Path):
        data = json.loads(data.read_text(encoding="utf-8"))
    elif isinstance(data, str):
        data = json.loads(data)
    if not isinstance(data, Mapping) or not isinstance(data.get("providers"), list):
        raise ValueError('provider definitions must be an object with a "providers" list')
    out = []
    for index, item in enumerate(data["providers"]):
        where = f"providers[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{where} must be an object")
        if unknown := set(item) - _FIELDS:
            raise ValueError(f"{where}: unknown fields {sorted(unknown)}")
        for name in ("id", "name", "category"):
            if not isinstance(item.get(name), str) or not item[name]:
                raise ValueError(f"{where}.{name} must be a non-empty string")
        if item.get("purpose") not in (None, *_PURPOSES):
            raise ValueError(f"{where}.purpose must be one of {', '.join(_PURPOSES)}")
        provider = MartechProvider(
            id=item["id"],
            name=item["name"],
            category=item["category"],
            version=str(item.get("version", "1")),
            purpose=item.get("purpose"),
            vendor=str(item.get("vendor") or item["id"]),
            hosts=tuple(h.lower() for h in _strings(item, "hosts", where)),
            scripts=_rules(item, "scripts", where),
            inline=_rules(item, "inline", where),
            beacons=_endpoints(item, where),
            id_fields=_strings(item, "id_fields", where),
            event_fields=_strings(item, "event_fields", where),
        )
        if not (provider.scripts or provider.inline or provider.beacons):
            raise ValueError(f"{where} needs scripts, inline or endpoints to be detected by")
        out.append(provider)
    return tuple(out)
