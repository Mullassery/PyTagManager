"""Passive security hygiene observed while auditing tags.

**Passive only.** Nothing here sends attack traffic: no injection payloads,
no form submissions, no forged origins. It reads what rendering the page
already produced (the document's response headers, the responses the page
itself fetched, the forms in the HTML, the tag hits) and flags preventive
gaps. Whether a form is actually vulnerable to SQL injection can only be
established by authorised, active testing, which this tool does not do.

What it flags, and why it matters for tagging:

* `security.form_get_sensitive`: a GET form with email/password/card-like
  fields puts them in the URL, which GA4 collects as `page_location`.
* `privacy.pii_in_hit`: an email address, phone number or card number in a
  GA4/Meta hit's parameters.
* `security.form_insecure` / `security.form_cross_origin`: a form posting
  over http, or to another site.
* `security.cors_credentials_wildcard` / `security.cors_reflects_origin`:
  a response from the site's own domains (its APIs, not vendors') allows
  any (or the caller's) origin *with* credentials. Whether an endpoint
  echoes back *any* origin needs an active test with a forged Origin,
  which this scan does not send.
* `security.missing_csp`, `security.missing_frame_protection`,
  `security.missing_hsts`: headers that limit injected scripts (and the
  tags they could add), clickjacking and downgrade attacks.
* `security.cookie_flags`: cookies set by the server without `Secure`,
  `HttpOnly` or `SameSite`.
* `security.mixed_content`: http requests from an https page.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Mapping, Sequence
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

_SENSITIVE_FIELD = re.compile(
    r"(e-?mail|passw|pwd|card|cc-?num|cvv|cvc|ssn|iban|phone|tel\b)", re.I
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\d])\+\d[\d\s().-]{8,}\d")
# Parameters that carry site data (page URL/title/referrer, event and user
# parameters, items). Vendor-internal ids (_p, cid, sid, ...) are skipped:
# random numbers can pass a card checksum.
_DATA_PARAM = re.compile(r"^(dl|dr|dt|uid|ud|rl|ep\..+|up\..+|pr\d+|cd\[.+\]|cd\..+)$")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def _luhn(digits: str) -> bool:
    d = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(d) <= 19:
        return False
    total = 0
    for i, n in enumerate(reversed(d)):
        if i % 2:
            n *= 2
            n -= 9 if n > 9 else 0
        total += n
    return total % 10 == 0


class _Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "form":
            self._current = {
                "method": (a.get("method") or "get").lower(),
                "explicit_method": bool(a.get("method")),
                "action": a.get("action", ""),
                "fields": [],
            }
            self.forms.append(self._current)
        elif tag in ("input", "textarea", "select") and self._current is not None:
            if a.get("type", "").lower() in (
                "hidden",
                "submit",
                "button",
                "image",
                "reset",
                "checkbox",
                "radio",
            ):
                return
            self._current["fields"].append(
                {
                    "name": a.get("name", ""),
                    "type": a.get("type", "text").lower(),
                    "autocomplete": a.get("autocomplete", ""),
                }
            )

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._current = None


def _site(host: str) -> str:
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def scan(
    page_url: str,
    html: str,
    *,
    document_headers: Mapping[str, str] | None = None,
    responses: Sequence[Mapping[str, Any]] = (),
    set_cookies: Sequence[str] = (),
    requests: Sequence[str] = (),
    hits: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Findings (as `site_audit` findings, stage `security`) for one page.

    `document_headers`: the page's own response headers (lower-case keys).
    `responses`: `{"url", "headers"}` for responses the page fetched.
    `set_cookies`: the document's `Set-Cookie` header values.
    `requests`: every URL the page requested. `hits`: parsed tag hits
    (`tag_timeline.parse_hit` dicts)."""
    findings: list[dict[str, Any]] = []
    page = urlsplit(page_url)
    https = page.scheme == "https"

    def add(
        rule: str,
        severity: str,
        message: str,
        fix: str,
        evidence: Mapping[str, Any] | None = None,
        tag_id: str | None = None,
    ) -> None:
        findings.append(
            {
                "stage": "security",
                "rule": rule,
                "severity": severity,
                "url": page_url,
                "tag_id": tag_id,
                "message": message,
                "fix": fix,
                "evidence": dict(evidence or {}),
            }
        )

    parser = _Forms()
    with contextlib.suppress(Exception):  # malformed HTML: keep what was parsed
        parser.feed(html or "")
    for form in parser.forms:
        action = urljoin(page_url, form["action"] or page_url)
        target = urlsplit(action)
        sensitive = [
            f["name"] or f["type"]
            for f in form["fields"]
            if f["type"] in ("password", "email", "tel")
            or _SENSITIVE_FIELD.search(f["name"] + " " + f["autocomplete"])
        ]
        if form["method"] == "get" and sensitive and form["explicit_method"]:
            add(
                "security.form_get_sensitive",
                "high",
                f"A GET form sends {', '.join(sensitive)} in the URL; GA4 and other tags collect the URL "
                "(page_location), so the values end up in analytics and server logs.",
                "Submit it with POST, or strip these parameters before tags read the URL.",
                {"action": action, "fields": sensitive},
            )
        elif form["method"] == "get" and sensitive:
            add(
                "security.form_get_sensitive",
                "medium",
                f"A form with {', '.join(sensitive)} has no method, so if its script fails it submits them "
                "in the URL (GET), where GA4 and other tags collect them.",
                'Set method="post" on the form.',
                {"action": action, "fields": sensitive, "method": "default"},
            )
        if target.scheme == "http" and (
            https or any(f["type"] == "password" for f in form["fields"])
        ):
            add(
                "security.form_insecure",
                "high",
                f"A form posts to {action} over http.",
                "Post the form over https.",
                {"action": action},
            )
        elif target.hostname and page.hostname and _site(target.hostname) != _site(page.hostname):
            add(
                "security.form_cross_origin",
                "info",
                f"A form posts to another site ({target.hostname}).",
                "Confirm the receiving site is intended and protected (CSRF tokens, input validation server-side).",
                {"action": action},
            )

    for hit in hits:
        for key, value in hit.get("params", {}).items():
            if not _DATA_PARAM.match(key):
                continue
            text = str(value)
            kind = None
            if _EMAIL.search(text):
                kind = "email address"
            elif _PHONE.search(text):
                kind = "phone number"
            else:
                for m in _CARD.findall(text):
                    if _luhn(m):
                        kind = "card number"
                        break
            if kind:
                add(
                    "privacy.pii_in_hit",
                    "high",
                    f"{hit['tag_id']} received a {kind} in parameter '{key}' ('{hit['event']}' event).",
                    "Remove it before the tag fires (redact the URL or the dataLayer value); vendors forbid "
                    "sending personal data in hits.",
                    {"parameter": key, "kind": kind},
                    tag_id=hit["tag_id"],
                )
                break

    headers = {k.lower(): v for k, v in (document_headers or {}).items()}
    if document_headers is not None:
        csp = headers.get("content-security-policy", "")
        if not csp:
            add(
                "security.missing_csp",
                "medium",
                "No Content-Security-Policy: any injected script can load and run tags, and nothing limits where "
                "data is sent.",
                "Add a CSP that allows your tag manager and vendors explicitly (script-src, connect-src).",
            )
        if "frame-ancestors" not in csp and not headers.get("x-frame-options"):
            add(
                "security.missing_frame_protection",
                "low",
                "Neither X-Frame-Options nor CSP frame-ancestors is set: the page can be framed (clickjacking), "
                "and clicks in a framing page can trigger its tags.",
                "Set CSP frame-ancestors (or X-Frame-Options).",
            )
        if https and not headers.get("strict-transport-security"):
            add(
                "security.missing_hsts",
                "low",
                "No Strict-Transport-Security header.",
                "Set Strict-Transport-Security with a long max-age.",
            )

    for cookie in set_cookies:
        name = cookie.split("=", 1)[0].strip()
        attrs = cookie.lower()
        missing = [
            flag
            for flag, present in (
                ("Secure", "secure" in attrs),
                ("HttpOnly", "httponly" in attrs),
                ("SameSite", "samesite" in attrs),
            )
            if not present
        ]
        if https and missing:
            add(
                "security.cookie_flags",
                "low",
                f"Cookie '{name}' is set without {', '.join(missing)}.",
                "Set Secure, HttpOnly (unless scripts must read it) and SameSite.",
                {"cookie": name, "missing": missing},
            )

    seen_cors: set[str] = set()
    for response in responses:
        h = {k.lower(): v for k, v in (response.get("headers") or {}).items()}
        allow = h.get("access-control-allow-origin", "")
        creds = h.get("access-control-allow-credentials", "").lower() == "true"
        host = urlsplit(response["url"]).hostname or ""
        if not allow or not creds or host in seen_cors:
            continue
        if page.hostname and _site(host) != _site(page.hostname):
            continue  # a vendor's endpoint (tag collectors, CDNs): not the site's to fix
        if allow == "*":
            seen_cors.add(host)
            add(
                "security.cors_credentials_wildcard",
                "high",
                f"{host} answers with Access-Control-Allow-Origin: * and Allow-Credentials: true.",
                "Allow only named origins when credentials are allowed.",
                {"url": response["url"]},
            )
        elif (
            page.hostname
            and allow.rstrip("/") == f"{page.scheme}://{page.netloc}"
            and _site(host) != _site(page.hostname)
        ):
            seen_cors.add(host)
            add(
                "security.cors_reflects_origin",
                "medium",
                f"{host} allows this page's origin with credentials; if it echoes back any Origin it is sent, "
                "other sites can read its responses with the visitor's cookies.",
                "Check that the endpoint allows a fixed list of origins.",
                {"url": response["url"], "allowed": allow},
            )

    if https:
        insecure = sorted({u for u in requests if u.startswith("http://")})
        if insecure:
            add(
                "security.mixed_content",
                "medium",
                f"{len(insecure)} request(s) over http from an https page.",
                "Load every resource and send every tag hit over https.",
                {"requests": insecure[:10]},
            )
    return findings


def query_has_sensitive_fields(url: str) -> list[str]:
    """Sensitive-looking parameter names in a URL's query string."""
    return [k for k, _ in parse_qsl(urlsplit(url).query) if _SENSITIVE_FIELD.search(k)]
