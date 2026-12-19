"""Tests for `pytagmanager.intent.ollama_classifier.OllamaIntentClassifier`,
the real LLM-backed `IntentClassifier` implementation (backed by a locally
running Ollama model, not a hosted API -- see the module docstring for why).

No test calls a live model: the fallback-path tests point at a
guaranteed-unreachable port and run everywhere.
"""

from __future__ import annotations

from pytagmanager import _core
from pytagmanager.intent.base import IntentResult, PageContext
from pytagmanager.intent.ollama_classifier import (
    OllamaIntentClassifier,
)


def _add_to_cart_node():
    graph = _core.parse_html(
        '<html><body><button data-testid="add-to-cart" aria-label="Add to cart">Add to Cart</button></body></html>',
        "https://example.com/product",
    )
    return next(n for n in graph.nodes if n.tag == "button")


def _context():
    return PageContext(url="https://example.com/product", page_title="Widget - Product Page")


# -- fallback path (always runs; points at an unreachable port) -------------


def test_classify_falls_back_to_heuristic_when_ollama_unavailable():
    classifier = OllamaIntentClassifier(base_url="http://127.0.0.1:1")  # nothing listens on port 1
    assert classifier.is_available() is False

    result = classifier.classify(_add_to_cart_node(), _context())

    assert isinstance(result, IntentResult)
    assert (
        result.business_objective == "Purchase Intent"
    )  # deterministic keyword match: "add to cart"
    assert "Ollama unavailable" in result.rationale


def test_classify_fallback_returns_none_objective_for_unmatched_element():
    classifier = OllamaIntentClassifier(base_url="http://127.0.0.1:1")
    graph = _core.parse_html(
        "<html><body><div>just some text</div></body></html>", "https://example.com"
    )
    div = graph.nodes[0]

    result = classifier.classify(div, _context())

    assert result.business_objective == "None"
    assert result.confidence == 0.0
    assert "Ollama unavailable" in result.rationale


def test_is_available_false_for_unreachable_host():
    classifier = OllamaIntentClassifier(base_url="http://127.0.0.1:1", timeout=1.0)
    assert classifier.is_available() is False
