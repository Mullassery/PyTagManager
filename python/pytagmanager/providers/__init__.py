"""One registry of marketing and analytics technologies, shared by every
scanner. See docs/PROVIDERS.md."""

from pytagmanager.providers import advertising, analytics, automation, google, tools
from pytagmanager.providers.adobe import PROVIDERS as _ADOBE
from pytagmanager.providers.base import (
    BEACON,
    SCRIPT,
    Hit,
    MartechProvider,
    PageMatch,
    ProviderMatch,
    Rule,
    endpoint,
)
from pytagmanager.providers.registry import ProviderRegistry, load_providers
from pytagmanager.providers.request import TrackingRequest
from pytagmanager.providers.traffic import ProviderTraffic, summarize

# Order matters for consent attribution only: the first provider whose hosts
# match a request names its vendor and purpose.
registry = ProviderRegistry(
    (
        *google.PROVIDERS,
        *_ADOBE,
        *analytics.PROVIDERS,
        *advertising.PROVIDERS,
        *automation.PROVIDERS,
        *tools.PROVIDERS,
    )
)

__all__ = [
    "BEACON",
    "SCRIPT",
    "Hit",
    "MartechProvider",
    "PageMatch",
    "ProviderMatch",
    "ProviderRegistry",
    "ProviderTraffic",
    "Rule",
    "TrackingRequest",
    "endpoint",
    "load_providers",
    "registry",
    "summarize",
]
