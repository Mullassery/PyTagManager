"""MudFish snapshot page states in audit diffs (version_control.page_states).

The store here is written with sqlite3 from MudFish's docs/SNAPSHOT_FORMAT.md,
so the test also checks that PyTagManager reads any conforming store, not
only ones it wrote itself (the Rust integration tests cover writing).
"""

from __future__ import annotations

import sqlite3

import pytest
from pytagmanager.discovery import crawl as crawl_module
from pytagmanager.version_control.diff import diff_snapshots, format_diff_report
from pytagmanager.version_control.page_states import load_page_states
from pytagmanager.version_control.snapshot import CrawlSnapshot, SnapshotPage

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO meta VALUES ('format_version', '1');
CREATE TABLE runs (run_id TEXT PRIMARY KEY, seed_url TEXT NOT NULL,
    started_at_ms INTEGER NOT NULL, finished_at_ms INTEGER, status TEXT NOT NULL,
    truncated_by TEXT, crawler TEXT NOT NULL, config_json TEXT NOT NULL);
CREATE TABLE pages (url TEXT PRIMARY KEY, first_seen_run TEXT NOT NULL,
    first_seen_ms INTEGER NOT NULL, purged_at_ms INTEGER);
CREATE TABLE snapshots (run_id TEXT NOT NULL, url TEXT NOT NULL,
    observed_at_ms INTEGER NOT NULL, outcome TEXT NOT NULL, depth INTEGER NOT NULL,
    discovered_from TEXT, final_url TEXT, status_code INTEGER, content_type TEXT,
    fetched_via TEXT, body_sha256 TEXT, rendered_sha256 TEXT, text_sha256 TEXT,
    metadata_sha256 TEXT, etag TEXT, last_modified TEXT, revalidated_from_run TEXT,
    error TEXT, PRIMARY KEY (run_id, url));
CREATE TABLE blobs (sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL,
    stored_at_ms INTEGER NOT NULL, purged_at_ms INTEGER);
"""

SITE = "https://shop.test"


def write_store(root, runs):
    """`runs`: [(run_id, status, [(path, outcome, status_code, text_hash, final_path)])]."""
    root.mkdir(exist_ok=True)
    db = sqlite3.connect(root / "snapshots.sqlite")
    db.executescript(SCHEMA)
    for index, (run_id, status, pages) in enumerate(runs):
        db.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, 'pytagmanager/test', '{}')",
            (
                run_id,
                SITE + "/",
                1000 * (index + 1),
                1000 * (index + 1) + 1,
                status,
                "max_urls" if status == "truncated" else None,
            ),
        )
        for path, outcome, code, text_hash, final_path in pages:
            url = SITE + path
            db.execute("INSERT OR IGNORE INTO pages VALUES (?, ?, ?, NULL)", (url, run_id, 1))
            db.execute(
                "INSERT INTO snapshots (run_id, url, observed_at_ms, outcome, depth, final_url, "
                "status_code, content_type, text_sha256, metadata_sha256) "
                "VALUES (?, ?, ?, ?, 1, ?, ?, 'text/html', ?, 'm')",
                (
                    run_id,
                    url,
                    5000 + index,
                    outcome,
                    SITE + final_path if final_path else None,
                    code,
                    text_hash,
                ),
            )
    db.commit()
    db.close()


def snapshot(paths):
    return CrawlSnapshot(
        format_version=1,
        created_at="2026-12-14T00:00:00Z",
        root_url=SITE + "/",
        pages=[SnapshotPage(url=SITE + p, status=200, nodes=[], recommendations=[]) for p in paths],
    )


@pytest.fixture
def store(tmp_path):
    root = tmp_path / "snaps"
    write_store(
        root,
        [
            (
                "run-1",
                "complete",
                [
                    ("/", "fetched", 200, "h", "/"),
                    ("/old", "fetched", 200, "o", "/old"),
                    ("/private", "fetched", 200, "p", "/private"),
                    ("/promo", "fetched", 200, "x", "/promo"),
                ],
            ),
            (
                "run-2",
                "complete",
                [
                    ("/", "fetched", 200, "h2", "/"),
                    ("/old", "fetched", 404, None, "/old"),
                    ("/private", "robots_disallowed", None, None, None),
                    ("/promo", "fetched", 200, "x", "/sale"),
                    ("/new", "fetched", 200, "n", "/new"),
                ],
            ),
        ],
    )
    return root


def test_load_page_states_maps_urls_and_final_urls(store):
    states = load_page_states(store)
    assert (states.before_run, states.after_run) == ("run-1", "run-2")
    assert states.both_complete is True
    assert states.by_url[SITE + "/old"] == "removed"
    assert states.by_url[SITE + "/private"] == "blocked"
    assert states.by_url[SITE + "/new"] == "new_page"
    assert states.by_url[SITE + "/"] == "content_changed"
    assert states.by_url[SITE + "/promo"] == "redirected"
    assert states.by_url[SITE + "/sale"] == "redirected", "matched by final URL too"
    assert states.label(SITE + "/old") == "returns 404/410"
    assert states.label(SITE + "/nowhere") is None
    assert states.summary["removed"] == 1


def test_diff_names_why_pages_were_removed(store):
    old = snapshot(["/", "/old", "/private", "/promo"])
    new = snapshot(["/", "/sale", "/new"])
    plain = diff_snapshots(old, new)
    assert plain.page_states == {} and plain.both_audits_complete is None, "unchanged default"

    report = diff_snapshots(old, new, page_states=load_page_states(store))
    assert report.removed_pages == plain.removed_pages
    assert report.page_states[SITE + "/old"] == "returns 404/410"
    assert report.page_states[SITE + "/private"] == "blocked by robots.txt"
    assert report.page_states[SITE + "/promo"] == "now redirects elsewhere"
    assert report.page_states[SITE + "/new"] == "new page"
    text = format_diff_report(report)
    assert f"  - {SITE}/old (returns 404/410)" in text
    assert f"  - {SITE}/private (blocked by robots.txt)" in text
    assert "was capped" not in text
    plain_text = format_diff_report(plain)
    assert f"  - {SITE}/old\n" in plain_text, "no state annotations without a store"


def test_a_capped_audit_is_called_out(tmp_path):
    root = tmp_path / "capped"
    write_store(
        root,
        [
            (
                "run-1",
                "complete",
                [("/", "fetched", 200, "h", "/"), ("/deep", "fetched", 200, "d", "/deep")],
            ),
            ("run-2", "truncated", [("/", "fetched", 200, "h", "/")]),
        ],
    )
    states = load_page_states(root)
    assert states.both_complete is False
    assert states.by_url[SITE + "/deep"] == "not_observed"
    report = diff_snapshots(snapshot(["/", "/deep"]), snapshot(["/"]), page_states=states)
    text = format_diff_report(report)
    assert "one of the audits was capped" in text
    assert f"{SITE}/deep (not reached (an audit was capped))" in text


def test_unknown_runs_raise_value_error(store):
    with pytest.raises(ValueError):
        load_page_states(store, before="nope")


def test_crawl_site_passes_snapshot_options_and_defaults_to_off(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(crawl_module._core, "crawl", lambda url, **kw: calls.append(kw) or [])
    crawl_module.crawl_site("https://example.com")
    crawl_module.crawl_site("https://example.com", snapshot_store=tmp_path, revalidate=False)
    assert calls[0]["snapshot_store"] is None and calls[0]["revalidate"] is True
    assert calls[1]["snapshot_store"] == str(tmp_path) and calls[1]["revalidate"] is False
