"""Page-level states from a MudFish snapshot store, for audit diffs.

`crawl_site(..., snapshot_store=DIR)` records each audit crawl in MudFish's
snapshot format. Comparing two of those runs says what happened to each page
at the HTTP level -- returned 404, blocked by robots.txt, unreachable, no
longer linked, not reached because the audit was capped, redirected, or
unchanged -- which an element-level diff of two saved crawl snapshots cannot
tell apart (a page missing from the newer snapshot looks the same in every
one of those cases).

The store is a standard MudFish store: `mudfish diff --store DIR` and
QuillSift's `extract_changed`/`diff_extractions` read it unchanged.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from pytagmanager import _core

# MudFish's change names, phrased for an audit report.
CHANGE_LABELS: dict[str, str] = {
    "new_page": "new page",
    "newly_observed": "first reached in this audit (an audit was capped)",
    "new_unavailable": "new, but could not be fetched",
    "removed": "returns 404/410",
    "unlinked": "no longer linked from the site",
    "not_observed": "not reached (an audit was capped)",
    "unavailable": "could not be fetched (error or 5xx)",
    "blocked": "blocked by robots.txt",
    "recovered": "reachable again",
    "still_unavailable": "still could not be fetched",
    "content_changed": "page content changed",
    "metadata_changed": "title, description or canonical changed",
    "links_changed": "links changed",
    "redirected": "now redirects elsewhere",
    "unchanged": "content unchanged",
}


@dataclass(frozen=True)
class PageStates:
    """How each page changed between two snapshot runs."""

    before_run: str
    after_run: str
    both_complete: bool
    summary: dict[str, int]
    # Page URL -> MudFish change name. Keyed by the URL as crawled and by
    # its URL after redirects, so pages from `crawl_site()` (which reports
    # the final URL) match either way.
    by_url: dict[str, str] = field(default_factory=dict)

    def label(self, url: str) -> str | None:
        """The audit-report phrase for `url`'s change, if known."""
        change = self.by_url.get(url)
        return CHANGE_LABELS.get(change, change) if change else None


def load_page_states(
    store: str | os.PathLike[str],
    before: str = "previous",
    after: str = "latest",
) -> PageStates:
    """Compare two runs of the snapshot store at `store`. `before`/`after`
    are run ids, unique prefixes of one, "latest" or "previous".

    Raises `ValueError` when `store` is not a snapshot store or a run
    reference matches no run or several.
    """
    diff = json.loads(_core.snapshot_page_states(os.fspath(store), before, after))
    by_url: dict[str, str] = {}
    for page in diff["pages"]:
        change = page["change"]
        by_url[page["url"]] = change
        for side in ("before", "after"):
            record = page.get(side) or {}
            final_url = record.get("final_url")
            if final_url:
                by_url.setdefault(final_url, change)
    return PageStates(
        before_run=diff["before"]["run_id"],
        after_run=diff["after"]["run_id"],
        both_complete=diff["both_complete"],
        summary=dict(diff["summary"]),
        by_url=by_url,
    )
