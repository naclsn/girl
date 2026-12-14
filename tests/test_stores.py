"""
tested public api:

def store(self, world, key, data)
def load(self, world, key)
def tagrun(self, world, tag)
async def beginrun(self, world)
async def finishrun(self, world)
async def loadrun(self, runid)
async def listruns(self, id, *, min_ts, max_ts, tags)
async def knowntags(self)
"""

import asyncio
import sqlite3
import zlib
from datetime import timedelta

import aiosqlite
from pytest import FixtureRequest
from pytest import mark
from pytest import raises
from pytest_asyncio import fixture

from girl.app import App
from girl.store.base import RunInfoFull
from girl.store.base import SearchTagSets
from girl.store.base import Store
from girl.store.memory import BackendMemory
from girl.store.sqlite import BackendSqlite
from girl.world import World


@fixture(
    params=[
        (BackendMemory, ()),
        (BackendSqlite, (":memory:",)),
    ],
    ids=lambda cls_args: cls_args[0].__name__,
)
async def store(request: FixtureRequest):
    cls, args = request.param
    async with Store(cls(*args)) as store:
        yield store


@mark.asyncio
async def test_status(store: Store):
    # fairly useless, but what do you want...
    assert type(await store._backend.status()) == str


@mark.asyncio
async def test_run_not_found(store: Store):
    with raises(LookupError):
        await store.loadrun("no")


@mark.asyncio
async def test_listruns_sorted(store: Store):
    """
    listruns should be sorted by ts (start of run)
    even if concurent runs cross over eachothers

    start order: one, two, three
    end order: three one two
    two waits for one waits for three

    one   ======
    two    ======
    three   ===
    """

    async def do(nth: int, start_waits_on: str, end_waits_on: str):
        nonlocal state

        async with gate:
            await gate.wait_for(lambda: start_waits_on == state)
            state = f"started:{nth}"
            gate.notify_all()

        async with World(App(store), "id") as world:
            expected[nth - 1] = world.runid
            hackhack = RunInfoFull(nth, world.runid, set(), {})
            store._ongoing["id", world.runid].info = hackhack

            await gate.acquire()
            await gate.wait_for(lambda: end_waits_on == state)
        state = f"ended:{nth}"
        gate.notify_all()
        gate.release()

    expected = [""] * 3
    state = "initial"
    gate = asyncio.Condition()
    await asyncio.gather(
        do(3, "started:2", "started:3"),
        do(2, "started:1", "ended:1"),
        do(1, "initial", "ended:3"),
    )
    assert "ended:2" == state  # mostly doc, not test

    actual = [run.runid for run in await store.listruns("id")]
    assert actual == expected


@mark.asyncio
async def test_compression(store: Store):
    store.compress = zlib.compress
    store.decompress = zlib.decompress

    async with World(App(store), "id") as world:
        runid = world.runid
        world.app.store.store(world, "key", b"bytes")
    async with World(App(store), "id", runid=runid) as world:
        assert world.app.store.load(world, "key") == b"bytes"


@mark.asyncio
async def test_full_life_cycle(store: Store):
    # fake event
    async with World(App(store), "id") as world:
        runid = world.runid
        world.tag("bidoof")
        world.app.store.store(world, "key", b"bytes")
        world.tag("kiwi", "coucou")

    assert await store.knowntags() == {"bidoof", "coucou", "kiwi"}
    infos = await store.listruns("id")
    assert len(infos) == 1
    assert infos[0].runid == runid
    assert infos[0].tags == {"bidoof", "coucou", "kiwi"}

    # replay run
    async with World(App(store), "id", runid=runid) as world:
        assert world.app.store.load(world, "key") == b"bytes"


@mark.asyncio
async def test_repeat_repeat(store: Store):
    async with World(App(store), "id") as world:
        runid = world.runid
        world.app.store.store(world, "key", b"bytes the first")
        world.app.store.store(world, "key", b"bytes the not-so-first")

    run = await store.loadrun(runid)
    assert run.data["key"][1] == b"bytes the first"
    assert run.data["key (0)"][1] == b"bytes the not-so-first"


@mark.asyncio
async def test_replay_multiple(store: Store):
    async with World(App(store), "id") as world:
        runid = world.runid
        world.app.store.store(world, "key", b"bytes")

    async def do(replayer: str):
        await gate.acquire()
        async with World(App(store), "id", runid=runid) as world:
            replaying.add(replayer)
            gate.notify_all()
            await gate.wait_for(lambda: 2 == len(replaying))
            gate.release()
            assert world.app.store.load(world, "key") == b"bytes"

    replaying = set[str]()
    gate = asyncio.Condition()
    await asyncio.gather(do("bob"), do("ada"))


@mark.parametrize(
    ("all", "any", "none", "expected"),
    [  # pyright: ignore[reportUnknownArgumentType]
        # fmt: off
        (set(), set(), set(), ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]),
        ({"prime", "triangle"}, set(), set(), ["one", "three"]),
        (set(), {"prime", "square"}, set(), ["one", "two", "three", "four", "five", "seven", "nine"]),
        (set(), set(), {"square", "triangle"}, ["zero", "two", "five", "seven", "eight"]),
        ({"prime"}, set(), {"odd"}, ["two"]),
        ({"odd", "even"}, set(), set(), []),
        ({"prime"}, set(), {"prime"}, []),
        ({"even"}, {"square", "triangle"}, {"prime"}, ["four", "six", "ten"]),
        # fmt: on
    ],
)
@mark.asyncio
async def test_search_tags(
    store: Store, all: set[str], any: set[str], none: set[str], expected: list[str]
):
    baba = [
        ("zero", set[str]()),
        ("one", {"odd", "prime", "square", "triangle"}),
        ("two", {"even", "prime"}),
        ("three", {"odd", "prime", "triangle"}),
        ("four", {"even", "square"}),
        ("five", {"odd", "prime"}),
        ("six", {"even", "triangle"}),
        ("seven", {"odd", "prime"}),
        ("eight", {"even"}),
        ("nine", {"odd", "square"}),
        ("ten", {"even", "triangle"}),
    ]
    for k, (runid, tags) in enumerate(baba, 1):
        await store._backend.storerun("id", runid, RunInfoFull(k, runid, tags, {}))

    res = await store.listruns("id", tags=SearchTagSets(all, any, none))
    assert [r.runid for r in res] == expected


@mark.asyncio
async def test_sqlite_from_connection():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    info = RunInfoFull(42, "runid", {"tag"}, {"key": (123, b"bytes")})
    async with BackendSqlite(conn) as backend:
        await backend.storerun("id", "runid", info)
        roundtrip = await backend.loadrun("runid")
    assert roundtrip == info


@mark.asyncio
async def test_sqlite_from_aioconnection():
    conn = aiosqlite.connect(":memory:")
    info = RunInfoFull(42, "runid", {"tag"}, {"key": (123, b"bytes")})
    async with BackendSqlite(conn) as backend:
        await backend.storerun("id", "runid", info)
        roundtrip = await backend.loadrun("runid")
    assert roundtrip == info


@mark.parametrize(
    ("roll", "expected"),
    [
        ({"roll_nb_entries": 2}, [3, 44444444444]),
        ({"roll_old_entries": timedelta(365)}, [44444444444]),
        # this is useless and doesn't test anything
        # ({"roll_nb_entries": 3, "roll_vacuums_size": 0}, []),
    ],
)
@mark.asyncio
async def test_sqlite_roll_vacuum(roll: ..., expected: list[int]):
    async def stuff(nth: int):
        info = RunInfoFull(nth, f"runid-{nth}", set(), {})
        await backend.storerun("id", info.runid, info)

    async with BackendSqlite(":memory:", **roll) as backend:
        await stuff(1)
        await stuff(2)
        await stuff(44444444444)  # far in the future (in y3378 lmao)
        await stuff(3)

        actual = [
            int(run.runid.removeprefix("runid-"))
            for run in await backend.listruns(
                "id", min_ts=0, max_ts=10e10, tags=SearchTagSets(set(), set(), set())
            )
        ]
    assert actual == expected
