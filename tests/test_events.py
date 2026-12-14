"""
tested public apis:

def summary(self)
def event(self, *a, **ka)
def handlers(self)
def handler(self, id)
def args_from_store(self, world)
def args_from_data(self, world, *a, **ka)
"""

from pytest import FixtureRequest
from pytest import mark
from pytest import raises
from pytest_asyncio import fixture

from girl.app import App
from girl.events.base import AlreadyObservedError
from girl.events.base import EventsBase
from girl.events.file import Path
from girl.events.web import Request
from girl.store.base import RunInfoFull
from girl.store.base import Store
from girl.store.memory import BackendMemory
from girl.world import World


@fixture
async def meme():
    async with Store(BackendMemory()) as store:
        yield App(store)


async def _h_cron(world: World):
    _ = world
    return None


async def _h_file(world: World, file: Path):
    _ = world
    _ = file
    return None


async def _h_web(world: World, req: Request):
    _ = world
    return req.respond(body=b"-")


async def _h_web_early(world: World, req: Request):
    _ = world
    yield req.respond(body=b"-")


@fixture(
    params=[  # pyright: ignore[reportUnknownArgumentType]
        (
            "cron",
            [
                (_h_cron, ((), (), (), ()), {}),
            ],
        ),
        (
            "file",
            [
                (_h_file, ("./", "*.txt"), {}),
            ],
        ),
        (
            "web",
            [
                (_h_web, ("localhost:12345", "*", "/hi"), {}),
                (_h_web_early, ("localhost:12345", "*", "/yo"), {}),
            ],
        ),
    ],
    ids=lambda cls_confs: cls_confs[0],
)
async def events(request: FixtureRequest, meme: App):
    en, confs = request.param
    e: EventsBase[object] = getattr(meme, en)
    for fn, a, ka in confs:
        e.event(*a, *ka)(fn)
    yield e


def test_summary(events: EventsBase[object]):
    # fairly useless, but what do you want...
    assert type(events.summary()) == str


def test_reclaim_handlers(events: EventsBase[object]):
    for id in events.handlers():
        h = events.handler(id)
        assert callable(h)
        # weird check ye, but these must *be* the actual functions
        # and i don't wanna do more test setting up dance
        assert h in {_h_cron, _h_file, _h_web, _h_web_early}

    with raises(LookupError):
        events.handler("garbage")


def test_already_observed(events: EventsBase[object]):
    for id in events.handlers():
        fn = events.handler(id)
        a, ka = events.handler_conf(id)
        with raises(AlreadyObservedError):
            events.event(*a, **ka)(fn)


@mark.asyncio
async def test_cron_afs(meme: App):
    mem: BackendMemory = meme.store._backend  # pyright: ignore[reportAssignmentType]
    mem._runs_by_runid["runid"] = RunInfoFull(
        1, "runid", set(), {"*path*": (2, b"/tmp/a.txt")}
    )
    async with World(meme, "id", runid="runid") as world:
        (reworld,) = meme.cron.args_from_store(world)
        assert reworld is world


@mark.asyncio
async def test_cron_afd(meme: App):
    async with World(meme, "id") as world:
        (reworld,) = meme.cron.args_from_data(world)
        assert reworld is world


@mark.asyncio
async def test_file_afs(meme: App):
    mem: BackendMemory = meme.store._backend  # pyright: ignore[reportAssignmentType]
    mem._runs_by_runid["runid"] = RunInfoFull(
        1, "runid", set(), {"*path*": (2, b"/tmp/a.txt")}
    )
    async with World(meme, "id", runid="runid") as world:
        reworld, file = meme.file.args_from_store(world)
        assert reworld is world
        assert str(file) == "/tmp/a.txt"


@mark.asyncio
async def test_file_afd(meme: App):
    async with World(meme, "id") as world:
        reworld, file = meme.file.args_from_data(world, "/tmp/a.txt")
        assert reworld is world
        assert str(file) == "/tmp/a.txt"


@mark.asyncio
async def test_web_afs(meme: App):
    mem: BackendMemory = meme.store._backend  # pyright: ignore[reportAssignmentType]
    mem._runs_by_runid["runid"] = RunInfoFull(
        1,
        "runid",
        set(),
        {
            "*request-url*": (2, b"GET /hi"),
            "*request-match*": (2, b"{}"),
            "*request-head*": (2, b"{}"),
            "*request-body*": (2, b"+"),
        },
    )
    async with World(meme, "id", runid="runid") as world:
        reworld, req = meme.web.args_from_store(world)
        assert reworld is world
        assert req.text == "+"


@mark.asyncio
async def test_web_afd(meme: App):
    async with World(meme, "id") as world:
        reworld, req = meme.web.args_from_data(
            world, "GET", "localhost:80", "/hi", body=b"+"
        )
        assert reworld is world
        assert req.text == "+"
