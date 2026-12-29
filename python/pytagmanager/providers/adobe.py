"""Adobe: Analytics, Web SDK and Edge, Launch, ECID, Target, Audience Manager."""

from __future__ import annotations

from collections.abc import Sequence

from pytagmanager.providers.base import (
    BEACON,
    IDENTITY,
    MEDIUM,
    Hit,
    MartechProvider,
    ProviderMatch,
    Rule,
    endpoint,
)
from pytagmanager.providers.request import TrackingRequest

_EDGE_PATH = r"/(?:.+/)?v\d+/(?:interact|collect)$"


class _Analytics(MartechProvider):
    """`/b/ss/<report suites>/` image requests. `pe` marks a link call."""

    def identify(self, request: TrackingRequest) -> tuple[str, ...]:
        suites = request.path.split("/b/ss/", 1)[-1].split("/", 1)[0]
        return tuple(s for s in suites.split(",") if s)

    def parse(self, request: TrackingRequest) -> list[Hit]:
        link = request.params.get("pe")
        event = (request.params.get("pev2") or link) if link else "page_view"
        return [Hit(event, request.params)]


class _Identity(MartechProvider):
    def classify(self, hits: Sequence[Hit]) -> str:
        return IDENTITY


class _Target(MartechProvider):
    """Target's own endpoint, or an Edge request that asks for offers."""

    def match(self, request: TrackingRequest) -> ProviderMatch | None:
        found = super().match(request)
        if found or not Rule(_EDGE_PATH).regex.search(request.address):
            return found
        if not any(
            request.values(f"{at}.personalization.schemas") for at in ("query", "events.query")
        ):
            return None
        return ProviderMatch(self, BEACON, MEDIUM, request.address, (), ("offers",), "interaction")


PROVIDERS = (
    _Target(
        id="adobe_target",
        name="Adobe Target",
        category="personalization",
        purpose="personalization",
        vendor="adobe",
        hosts=("tt.omtrdc.net",),
        scripts=(Rule(r"(?:^|/)at(?:[.-]v?\d[\d.]*)?(?:\.min)?\.js(?=$|[?#\"'])", MEDIUM),),
        inline=(
            Rule(
                r"targetGlobalSettings\s*=\s*\{(?:[^}]{0,400}?clientCode\s*:\s*['\"](?P<id>[\w-]+))?"
            ),
            Rule(r"\badobe\.target\.\w+\("),
            Rule(r"\bmboxCreate\("),
        ),
        beacons=(
            Rule(r"^(?!mboxedge)(?P<id>[^./]+)\.tt\.omtrdc\.net/"),
            endpoint("tt.omtrdc.net"),
        ),
        id_fields=("client",),
        default_event="offers",
    ),
    _Identity(
        id="adobe_ecid",
        name="Adobe ECID",
        category="identity",
        vendor="adobe",
        scripts=(Rule(r"(?:^|/)VisitorAPI(?:\.min)?\.js", MEDIUM),),
        inline=(Rule(r"\bVisitor\.getInstance\(\s*['\"](?P<id>[^'\"]+@AdobeOrg)"),),
        beacons=(endpoint("dpm.demdex.net", "/id"), endpoint("sc.omtrdc.net", "/id$")),
        id_fields=("d_orgid", "mcorgid"),
        default_event="identity",
    ),
    _Analytics(
        id="adobe_analytics",
        name="Adobe Analytics",
        category="analytics",
        purpose="analytics",
        vendor="adobe",
        hosts=("sc.omtrdc.net", "2o7.net"),
        scripts=(
            Rule(r"AppMeasurement[\w.-]*\.js", MEDIUM),
            Rule(r"(?:^|/)s_code[\w.-]*\.js", MEDIUM),
        ),
        inline=(Rule(r"\bs_gi\(\s*['\"](?P<id>[\w,.-]+)"), Rule(r"\.sc\.omtrdc\.net")),
        beacons=(
            endpoint("omtrdc.net", "/b/ss/"),
            endpoint("2o7.net", "/b/ss/"),
            Rule(r"^[^/]+/b/ss/[^/]+/", MEDIUM),
        ),
    ),
    MartechProvider(
        id="adobe_edge",
        name="Adobe Experience Platform",
        category="analytics",
        purpose="analytics",
        vendor="adobe",
        hosts=("adobedc.net",),
        scripts=(
            Rule(r"adoberesources\.net/alloy/[^\"'\s]*\.js"),
            Rule(r"(?:^|/)alloy(?:\.standalone)?(?:\.min)?\.js", MEDIUM),
        ),
        inline=(
            Rule(
                r"\balloy\(\s*['\"]configure['\"](?:[^)]{0,400}?(?:edgeConfigId|datastreamId)"
                r"['\"]?\s*:\s*['\"](?P<id>[\w:-]+))?"
            ),
            Rule(r"edge\.adobedc\.net"),
        ),
        beacons=(
            endpoint("adobedc.net", _EDGE_PATH),
            Rule(rf"^[^/]+/ee{_EDGE_PATH}", MEDIUM),
        ),
        id_fields=("configId", "datastreamId"),
        event_fields=("events.xdm.eventType",),
    ),
    MartechProvider(
        id="adobe_launch",
        name="Adobe Launch/DTM",
        category="analytics",
        scripts=(
            Rule(
                r"assets\.adobedtm\.com(?:/[^\"'\s?]*?/?"
                r"(?P<id>(?:launch|satelliteLib)-[\w-]+?)(?:\.min)?\.js)?"
            ),
        ),
    ),
    MartechProvider(
        id="adobe_audience_manager",
        name="Adobe Audience Manager",
        category="ads",
        purpose="advertising",
        vendor="adobe",
        hosts=("demdex.net",),
        scripts=(Rule(r"(?:^|/)dil(?:\.min)?\.js", MEDIUM),),
        inline=(Rule(r"\bDIL\.create\(\s*\{(?:[^}]{0,400}?partner\s*:\s*['\"](?P<id>[\w-]+))?"),),
        beacons=(Rule(r"^(?!dpm\.)(?P<id>[^./]+)\.demdex\.net/event"),),
        default_event="signal",
    ),
)
