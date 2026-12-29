"""One outgoing request, decoded once for every provider: query string,
form-urlencoded, multipart and JSON bodies, one JSON value per line, and
JSON (plain or Base64) packed into a `data` parameter."""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any
from urllib.parse import parse_qsl, urlsplit

# Bodies larger than this are matched by URL only.
MAX_BODY_CHARS = 1_000_000
_PATH_MAX = 2000
_NOT_DATA_PATH = re.compile(r"\.(m?js|css|map|html?|json|woff2?|svg|ico)$", re.IGNORECASE)
_MULTIPART_FIELD = re.compile(
    r'name="([^"\r\n]+)"(?![^\r\n]*filename=)[^\r\n]*\r?\n(?:[^\r\n]+\r?\n)*\r?\n(.*?)\r?\n--',
    re.DOTALL,
)


def _load_json(text: str) -> Any:
    text = text.strip()
    if not text.startswith(("{", "[")):
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        pass
    try:  # one JSON value per line
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    except (ValueError, RecursionError):
        return None


def _load_packed(text: str) -> Any:
    found = _load_json(text)
    if found is not None:
        return found
    try:
        return _load_json(base64.b64decode(text + "=" * (-len(text) % 4)).decode("utf-8"))
    except (binascii.Error, ValueError):
        return None


@dataclass(frozen=True)
class TrackingRequest:
    url: str
    body: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)

    @cached_property
    def _parts(self):
        try:
            parts = urlsplit(self.url)
            _ = parts.hostname
        except ValueError:  # a malformed URL in a page's markup
            return urlsplit("")
        return parts

    @cached_property
    def host(self) -> str:
        return (self._parts.hostname or "").lower()

    @property
    def path(self) -> str:
        return self._parts.path

    @property
    def address(self) -> str:
        """Host and path: what endpoint rules match."""
        return f"{self.host}{self.path[:_PATH_MAX]}"

    @property
    def loads_code(self) -> bool:
        """The path is that of a script, style or page, not of a hit."""
        return bool(_NOT_DATA_PATH.search(self.path))

    @cached_property
    def query(self) -> dict[str, str]:
        return dict(parse_qsl(self._parts.query, keep_blank_values=True))

    @cached_property
    def _text(self) -> str:
        body = self.body or ""
        return body if len(body) <= MAX_BODY_CHARS else ""

    @cached_property
    def form(self) -> dict[str, str]:
        text = self._text.strip()
        if text.startswith("--") and "form-data" in text:
            return {m[1]: m[2] for m in _MULTIPART_FIELD.finditer(text)}
        if not text or text.startswith(("{", "[")) or "=" not in text:
            return {}
        return dict(parse_qsl(text, keep_blank_values=True))

    @cached_property
    def params(self) -> dict[str, str]:
        return {**self.query, **self.form}

    @cached_property
    def json(self) -> Any:
        found = _load_json(self._text)
        if found is None and self.params.get("data"):
            found = _load_packed(self.params["data"])
        return found

    def values(self, name: str) -> list[str]:
        """The non-empty values of a field: a query or form parameter, or a
        dotted path into the JSON body. Lists are followed at every step."""
        found = [self.params[name]] if self.params.get(name) else []
        found += [
            str(v)
            for v in _walk(self.json, name.split("."))
            if isinstance(v, (str, int, float)) and not isinstance(v, bool) and v != ""
        ]
        return list(dict.fromkeys(found))


def _walk(node: Any, path: list[str]) -> Iterator[Any]:
    if isinstance(node, list):
        for item in node:
            yield from _walk(item, path)
    elif not path:
        yield node
    elif isinstance(node, dict) and path[0] in node:
        yield from _walk(node[path[0]], path[1:])
