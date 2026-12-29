"""Browser/server tag overlap, checked in unison with PyTagShield.

PyTagManager audits the web GTM container and what the browser sends;
PyTagShield audits server-side GTM. Neither replaces GTM. The same GA4
measurement id or Meta pixel is often sent from both sides; done wrong,
every event is counted twice.

Each side publishes a document, neither with credentials or URLs:

* `pytagmanager.client_tags.v1`, from here: the browser tags that send
  straight to the vendor (`client_tags_from_container`, or
  `runtime.tag_timeline.client_tags_from_timeline` for what a page
  actually sent). Tags that send through a server container are one path,
  not two, and are left out.
* `pytagshield.destinations.v1`, from PyTagShield (`pytagshield-server
  --manifest --sgtm server-container.json`): the server tags.

`check()` applies the same rules as PyTagShield's `check_overlap`; the
vectors in `tests/python/fixtures/overlap-vectors.v1.json` are shared with
PyTagShield, so the two tools always agree. PyTagShield is not needed to run
this check.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

CLIENT_TAGS_SCHEMA = "pytagmanager.client_tags.v1"
DESTINATIONS_SCHEMA = "pytagshield.destinations.v1"

_GA4_ID = re.compile(r"^G-[A-Z0-9]{4,}$")
_VAR_REF = re.compile(r"^\{\{\s*([^}]+?)\s*\}\}$")
_FBQ_INIT = re.compile(r"fbq\(\s*['\"]init['\"]\s*,\s*['\"](\d{6,20})['\"]")
_FBQ_TRACK = re.compile(r"fbq\(\s*['\"]track(?:Custom)?['\"]\s*,\s*['\"]([^'\"]+)['\"]")
_SERVER_KEYS = {"server_container_url", "transport_url", "servercontainerurl", "transporturl"}


def _pattern_matches(pattern: str, value: str) -> bool:
    """PyTagShield's glob-lite: `*` any run, `?` one character."""
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, value, re.DOTALL) is not None


def _events_overlap(server: Iterable[str], client: Iterable[str]) -> bool:
    client = list(client)
    return any(_pattern_matches(s, c) or _pattern_matches(c, s) for s in server for c in client)


def check(server_tags: Mapping[str, Any], client_tags: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Findings, most severe first then by tag id: `overlap.double_count`
    (high), `overlap.meta_without_event_id` (medium) and
    `overlap.no_server_path` (info). Raises `ValueError` for a document with
    the wrong schema."""
    if server_tags.get("schema") != DESTINATIONS_SCHEMA:
        raise ValueError(f"destinations: schema must be {DESTINATIONS_SCHEMA}")
    if client_tags.get("schema") != CLIENT_TAGS_SCHEMA:
        raise ValueError(f"client tags: schema must be {CLIENT_TAGS_SCHEMA}")
    enabled = [d for d in server_tags.get("destinations", []) if d.get("enabled")]
    findings: list[dict[str, Any]] = []
    for tag in client_tags.get("tags", []):
        tag_id = tag["tag_id"]
        events = tag.get("events") or ["*"]
        has_server = False
        for dest in enabled:
            if not any(
                i.strip().lower() == tag_id.strip().lower() for i in dest.get("tag_ids", [])
            ):
                continue
            has_server = True
            if not _events_overlap(dest.get("events") or ["*"], events):
                continue
            server = (
                f"server-side GTM tag '{dest['name']}'"
                if dest.get("source", "pytagshield") == "sgtm"
                else f"PyTagShield destination '{dest['name']}'"
            )
            if tag_id.lower().startswith("meta:"):
                if not tag.get("sends_event_id"):
                    findings.append(
                        {
                            "rule": "overlap.meta_without_event_id",
                            "severity": "medium",
                            "tag_id": tag_id,
                            "destination": dest["name"],
                            "message": f"The browser pixel and {server} both send {tag_id} events, and the "
                            "browser sends no eventID, so Meta cannot tell the copies apart.",
                            "fix": "Send the same event id from both: set the pixel's eventID and the "
                            "Conversions API event_id from one value.",
                        }
                    )
            else:
                findings.append(
                    {
                        "rule": "overlap.double_count",
                        "severity": "high",
                        "tag_id": tag_id,
                        "destination": dest["name"],
                        "message": f"The browser sends {tag_id} directly and {server} sends the same events "
                        "to it again. GA4 does not deduplicate, so each event is counted twice.",
                        "fix": "Send the browser tag through the server container (its transport URL) "
                        "instead of directly, or stop one of the two from sending these events.",
                    }
                )
        if not has_server:
            findings.append(
                {
                    "rule": "overlap.no_server_path",
                    "severity": "info",
                    "tag_id": tag_id,
                    "destination": None,
                    "message": f"{tag_id} is sent only from the browser: visits where an ad blocker stops "
                    "the tag are not counted.",
                    "fix": "If the loss matters, send this tag through server-side GTM.",
                }
            )
    rank = {"high": 0, "medium": 1, "info": 2}
    findings.sort(key=lambda f: (rank[f["severity"]], f["tag_id"]))
    return findings


def _params(item: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    """Every (key, string value) under a GTM tag or variable, depth first."""
    stack: list[Any] = list(item.get("parameter") or [])
    while stack:
        node = stack.pop(0)
        if not isinstance(node, Mapping):
            continue
        key, value = node.get("key"), node.get("value")
        if isinstance(key, str) and isinstance(value, str):
            yield key, value
        for child in ("list", "map"):
            if isinstance(node.get(child), list):
                # A map entry is {"key": "name", ...} pairs: {"name": k, "value": v}
                entries = node[child]
                for e in entries:
                    if isinstance(e, Mapping) and isinstance(e.get("map"), list):
                        pairs = {
                            m.get("key"): m.get("value") for m in e["map"] if isinstance(m, Mapping)
                        }
                        name = pairs.get("name") or pairs.get("parameter") or pairs.get("fieldName")
                        val = pairs.get("value") or pairs.get("parameterValue")
                        if isinstance(name, str) and isinstance(val, str):
                            yield name, val
                stack.extend(entries)


def client_tags_from_container(export: Mapping[str, Any]) -> dict[str, Any]:
    """The browser tags of a web GTM container export that send straight to
    the vendor, as `pytagmanager.client_tags.v1`. Measurement ids held in
    Constant variables are resolved; a GA4 tag configured with a server
    container URL or transport URL is left out (it sends through the server
    container)."""
    version = export.get("containerVersion") or {}
    usage = [u.upper() for u in (version.get("container") or {}).get("usageContext") or []]
    if usage and "WEB" not in usage:
        raise ValueError(
            f"a {'/'.join(usage)} container, not a web container: PyTagShield audits server containers"
        )
    constants = {
        v.get("name"): val
        for v in version.get("variable") or []
        if v.get("type") == "c"
        for key, val in _params(v)
        if key == "value"
    }

    def resolve(value: str) -> str:
        ref = _VAR_REF.match(value.strip())
        return constants.get(ref.group(1), value) if ref else value.strip()

    tags: dict[str, dict[str, Any]] = {}

    def add(tag_id: str, event: str | None, event_id: bool, name: str) -> None:
        tag = tags.setdefault(
            tag_id, {"tag_id": tag_id, "name": name, "events": [], "sends_event_id": False}
        )
        if event and event not in tag["events"] and "*" not in tag["events"]:
            tag["events"].append(event)
        tag["sends_event_id"] = tag["sends_event_id"] or event_id

    for tag in version.get("tag") or []:
        if tag.get("paused"):
            continue
        name = str(tag.get("name") or tag.get("tagId") or "")
        params = list(_params(tag))
        via_server = any(
            k.replace("_", "").lower() in {s.replace("_", "") for s in _SERVER_KEYS} and v.strip()
            for k, v in params
        )
        kind = tag.get("type", "")
        if kind in ("googtag", "gaawc", "gaawe"):
            if via_server:
                continue
            ids = {
                resolve(v)
                for k, v in params
                if k in ("tagId", "measurementId", "measurementIdOverride")
            }
            event = next((resolve(v) for k, v in params if k == "eventName"), None)
            for mid in ids:
                if _GA4_ID.match(mid):
                    add(f"ga4:{mid}", event if kind == "gaawe" else "page_view", False, name)
        elif kind == "html":
            html = next((v for k, v in params if k == "html"), "")
            for pixel in _FBQ_INIT.findall(html):
                add(f"meta:{pixel}", None, "eventID" in html, name)
            for event in _FBQ_TRACK.findall(html):
                for tag_id in [t for t in tags if t.startswith("meta:")]:
                    add(tag_id, event, "eventID" in html, name)
        else:
            for key, value in params:
                if key.replace("_", "").lower() in ("pixelid", "pixelids"):
                    for pixel in re.split(r"[,\s]+", resolve(value)):
                        if pixel.isdigit():
                            add(
                                f"meta:{pixel}",
                                None,
                                any("eventid" in k.lower() for k, _ in params),
                                name,
                            )
    for tag in tags.values():
        tag["events"] = tag["events"] or ["*"]
    return {"schema": CLIENT_TAGS_SCHEMA, "tags": list(tags.values())}
