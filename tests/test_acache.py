import asyncio

from pytest import mark
from pytest import raises

from girl.gbits import acache


@mark.asyncio
async def test_caches():
    callcount = 0

    @acache
    async def f(x: float):
        nonlocal callcount
        callcount += 1
        return 2 * x + 1

    assert getattr(f, "cache_info")() == (0, 0, None, 0)
    assert 5 == await f(2)
    assert 1 == callcount
    assert 3 == await f(1)
    assert 2 == callcount
    assert 5 == await f(2)
    assert 2 == callcount
    assert getattr(f, "cache_info")() == (1, 2, None, 2)
    getattr(f, "cache_clear")()
    assert getattr(f, "cache_info")() == (0, 0, None, 0)


@mark.asyncio
async def test_exception():
    callcount = 0

    @acache
    async def f(x: float):
        nonlocal callcount
        callcount += 1
        return 1 / x

    with raises(ZeroDivisionError):
        await f(0)
    with raises(ZeroDivisionError):
        await f(0)
    assert 1 == callcount


@mark.asyncio
async def test_unhashable():
    @acache
    async def f(x: dict[str, int]):
        return sum(x.values())

    await f({"one": 1, "two": 2, "three": 3})
    await f({"one": 1, "two": 2, "three": 3})
    assert getattr(f, "cache_info")() == (0, 2, None, 0)


@mark.asyncio
async def test_concurrent():
    @acache
    async def f(x: float):
        await asyncio.sleep(0)
        return -x

    await asyncio.gather(*(f(k) for k in [1, 2, 1, 3, 2, 1, 3, 4, 1, 4, 2]))
    assert getattr(f, "cache_info")() == (11 - 4, 4, None, 4)


@mark.asyncio
async def test_maxsize():
    @acache(maxsize=3)
    async def f(x: float):
        return x**1 / 5

    for k in [1, 2, 1, 3, 2, 1, 3, 4, 1, 4, 2]:
        await f(k)
    # m m h m h h h m(len=4,drop:2) h h m(dropped)
    assert getattr(f, "cache_info")() == (6, 5, 3, 3)


@mark.asyncio
async def test_ignore():
    @acache(ignore_params={0, "bidoof"})
    async def f(first: set[str], used: int, /, *, bidoof: set[str]):
        _ = first, bidoof
        return used

    await f(set("abc"), 1, bidoof=set("abc"))
    await f(set("def"), 1, bidoof=set("abc"))  # not a new cache entry
    await f(set("abc"), 1, bidoof=set("def"))  # not a new cache entry
    await f(set("def"), 2, bidoof=set("def"))  # new cache entry
    assert getattr(f, "cache_info")() == (2, 2, None, 2)
