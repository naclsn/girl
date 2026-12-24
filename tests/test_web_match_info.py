from aiohttp.web import Response
from pytest import FixtureRequest
from pytest import fixture
from pytest import mark

from girl.events.web import EventsWeb
from girl.events.web import Request
from girl.world import World


@fixture(scope="module")
def web(request: FixtureRequest):
    _ = request  # unused atm
    web = EventsWeb(...)  # pyright: ignore[reportArgumentType]

    @web.event("host:42", "*", "/one")
    async def one(_w: World, _r: Request) -> Response: ...
    @web.event("host:42", "GET", "/two/{a}")
    async def one(_w: World, _r: Request) -> Response: ...
    @web.event("host:12345", "GET", "/{x}.{y}.{z}/")
    async def one(_w: World, _r: Request) -> Response: ...

    yield web


@mark.parametrize(
    ("bind", "rel_url", "match"),
    [
        ("host:42", "/one", {}),
        ("host:42", "/eno", None),  # no match
        ("host:24", "/one", None),  # no site
        ("host:42", "/two/", None),
        ("host:42", "/two/waa", {"a": "waa"}),
        ("host:12345", "/3.14.5", None),
        ("host:12345", "/3.14.5/", {"x": "3", "y": "14", "z": "5"}),
    ],
    ids=lambda p: p if isinstance(p, str) else "",
)
def test_match_info(
    web: EventsWeb, bind: str, rel_url: str, match: dict[str, str] | None
):
    assert web.match_info(bind, rel_url) == match
