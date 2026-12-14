// `#[pyfunction]`'s macro-generated wrapper code triggers a
// `clippy::useless_conversion` false positive on the `PyResult<T>` return
// path of every pyfunction in this crate (reproduced with a minimal
// pyo3 0.22 example independent of any of our own code -- see
// https://github.com/PyO3/pyo3/issues/2853 for the same class of
// pyo3/clippy interaction). An `#[allow]` on the function itself does not
// suppress it because the lint is attributed to a macro-generated sibling
// item, not the annotated item, so this is silenced crate-wide instead.
#![allow(clippy::useless_conversion)]

// pub(crate) internals need to be `pub` (not just `mod`) so that
// tests/*.rs integration tests -- compiled as a separate crate linked
// against the "rlib" artifact above -- can drive `crawler::crawl` and the
// DOM/error types directly, the same way the PyO3 wrapper functions below
// do internally.
pub mod crawler;
pub mod dom;
pub mod error;

use pyo3::prelude::*;

use crawler::{Cookie, NetworkRequest, Page};
use dom::{SemanticGraph, SemanticNode};

/// Crawl a site starting from `start_url` and return each visited page's
/// semantic DOM graph. Blocks the calling Python thread but releases the
/// GIL while the async crawl runs internally on a Tokio runtime.
/// `browser_mode` is one of "off" (default, zero overhead)/"auto" (render
/// pages that look like a near-empty client-rendered shell)/"always"
/// (render every HTML page) -- see `crawler::orchestrator::BrowserMode`.
/// `snapshot_store` (a directory) records the crawl in MudFish's snapshot
/// format; `revalidate` then asks the server whether each stored page
/// changed, so unchanged pages come back as `304` instead of downloads.
#[pyfunction]
#[pyo3(signature = (start_url, max_pages=50, concurrency=10, respect_robots=true, rate_limit_per_sec=None, headers=vec![], browser_mode="off", snapshot_store=None, revalidate=true))]
#[allow(clippy::too_many_arguments)]
fn crawl(
    py: Python<'_>,
    start_url: &str,
    max_pages: usize,
    concurrency: usize,
    respect_robots: bool,
    rate_limit_per_sec: Option<f64>,
    headers: Vec<(String, String)>,
    browser_mode: &str,
    snapshot_store: Option<std::path::PathBuf>,
    revalidate: bool,
) -> PyResult<Vec<Page>> {
    let result: Result<Vec<Page>, error::AppError> = py.detach(|| {
        let rt = tokio::runtime::Runtime::new().map_err(|e| {
            error::AppError::Internal(format!("failed to start tokio runtime: {e}"))
        })?;
        rt.block_on(crawler::orchestrator::crawl_with_snapshots(
            start_url,
            max_pages,
            concurrency,
            respect_robots,
            rate_limit_per_sec,
            headers,
            browser_mode,
            snapshot_store,
            revalidate,
        ))
    });
    result.map_err(PyErr::from)
}

/// How each page changed between two runs of a MudFish snapshot store (as
/// written by `crawl(..., snapshot_store=...)` or `mudfish crawl`), as a
/// JSON string: MudFish's run diff with every page listed. `before` and
/// `after` are run ids, unique prefixes, "latest" or "previous".
#[pyfunction]
#[pyo3(signature = (store, before="previous", after="latest"))]
fn snapshot_page_states(
    py: Python<'_>,
    store: std::path::PathBuf,
    before: &str,
    after: &str,
) -> PyResult<String> {
    let result = py.detach(|| -> Result<String, String> {
        let store = mudfish_snapshot::SnapshotStore::open(&store).map_err(|e| e.to_string())?;
        let diff = store
            .diff(
                before,
                after,
                mudfish_snapshot::DiffOptions {
                    include_unchanged: true,
                    skip_links: false,
                },
            )
            .map_err(|e| e.to_string())?;
        serde_json::to_string(&diff).map_err(|e| e.to_string())
    });
    result.map_err(pyo3::exceptions::PyValueError::new_err)
}

/// Parse already-fetched HTML (e.g. from a Python-side browser renderer)
/// into a semantic DOM graph, without crawling.
#[pyfunction]
fn parse_html(html: &str, url: &str) -> SemanticGraph {
    crate::dom::parser::parse_html(html, url)
}

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<SemanticNode>()?;
    m.add_class::<SemanticGraph>()?;
    m.add_class::<Page>()?;
    m.add_class::<NetworkRequest>()?;
    m.add_class::<Cookie>()?;
    m.add_function(wrap_pyfunction!(crawl, m)?)?;
    m.add_function(wrap_pyfunction!(parse_html, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_page_states, m)?)?;
    Ok(())
}
