"""Embedded tools that are not trackers: experiments, chat, payment, video."""

from __future__ import annotations

from pytagmanager.providers.base import MartechProvider, Rule


def _tool(id: str, name: str, category: str, pattern: str) -> MartechProvider:
    return MartechProvider(id=id, name=name, category=category, scripts=(Rule(pattern),))


PROVIDERS = (
    _tool("optimizely", "Optimizely", "experimentation", r"cdn\.optimizely\.com"),
    _tool("vwo", "VWO", "experimentation", r"dev\.visualwebsiteoptimizer\.com"),
    _tool("intercom", "Intercom", "chat", r"widget\.intercom\.io"),
    _tool("drift", "Drift", "chat", r"js\.driftt\.com"),
    _tool("zendesk_chat", "Zendesk Chat", "chat", r"static\.zdassets\.com"),
    _tool("stripe", "Stripe", "payment", r"js\.stripe\.com"),
    _tool("paypal", "PayPal", "payment", r"www\.paypal\.com/sdk/js"),
    _tool("youtube", "YouTube Embed API", "video", r"www\.youtube\.com/iframe_api"),
    _tool("vimeo", "Vimeo Player API", "video", r"player\.vimeo\.com/api/player\.js"),
)
