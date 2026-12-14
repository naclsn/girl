"""
tested public apis:

class ExtProxy(ABC):
    def key(self, conf, f, *a, **ka)
    async def generic(self, conf, f, *a, **ka)
class FileProxy
    def read_bytes(self, path)
    def write_bytes(self, path, data)
    def read_text(self, path)
    def write_text(self, path, data)
    def read_json(self, path)
    def write_json(self, path, data)
    def __call__(self, *path_bits)
    class RunPath
        def read_bytes(self)
        def write_bytes(self, data)
        def read_text(self)
        def write_text(self, data)
        def read_json(self)
        def write_json(self, data)
class WebProxy
    async def request(self, method, url, **kwargs)
    async def request_bytes(self, method, url, **kwargs)
    async def request_text(self, method, url, **kwargs)
    async def request_json(self, method, url, **kwargs)
"""

import json as jsonn
from collections.abc import Callable
from pathlib import Path as StdPath
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import patch

from pytest import FixtureRequest
from pytest import mark
from pytest import raises
from pytest_asyncio import fixture

from girl.app import App
from girl.proxy.ext import LoadingExtProxy
from girl.proxy.ext import StoringExtProxy
from girl.proxy.ext import ext_call
from girl.proxy.file import LoadingFileProxy
from girl.proxy.file import StoringFileProxy
from girl.proxy.file import _ProxyPath
from girl.proxy.web import LoadingWebProxy
from girl.proxy.web import StoringWebProxy
from girl.proxy.web import WebProxy
from girl.store.base import RunInfoFull
from girl.store.base import Store
from girl.store.memory import BackendMemory
from girl.world import World


@fixture
async def meme():
    async with Store(BackendMemory()) as store:
        yield App(store)


@fixture
async def storing_proxies(request: FixtureRequest, meme: App):
    _ = request  # unused atm
    async with World(
        meme,
        "id",
        ext_class=StoringExtProxy,
        file_class=StoringFileProxy,
        web_class=StoringWebProxy,
    ) as world:
        yield world


@fixture
async def loading_proxies(request: FixtureRequest, meme: App):
    _ = request  # unused atm
    mem: BackendMemory = meme.store._backend  # pyright: ignore[reportAssignmentType]
    mem._runs_by_runid["runid"] = RunInfoFull(1, "runid", set(), {})
    async with World(
        meme,
        "id",
        runid="runid",
        ext_class=LoadingExtProxy,
        file_class=LoadingFileProxy,
        web_class=LoadingWebProxy,
    ) as world:
        yield world


def _fileops[T](*ops: Callable[[_ProxyPath], T]) -> list[Callable[[_ProxyPath], T]]:
    return list(ops)


def _webops[T](*ops: Callable[[WebProxy], T]) -> list[Callable[[WebProxy], T]]:
    return list(ops)


@mark.asyncio
async def test_storing_ext(storing_proxies: World):
    called = False

    @ext_call("str")
    async def get_user_name(world: World, id: str) -> str:
        _ = world
        return "".join(reversed(id))

    @ext_call("none")
    async def set_user_name(world: World, id: str, name: str) -> None:
        _ = world, id, name
        nonlocal called
        called = True

    assert await get_user_name(storing_proxies, "hello") == "olleh"
    await set_user_name(storing_proxies, "hello", "bonjour")
    assert called

    # hack but don't use app.store.load bc world.is_new
    pair = storing_proxies.id, storing_proxies.runid
    info = storing_proxies.app.store._ongoing[pair].info
    assert info.data["get_user_name('hello')"][1] == b"olleh"
    # set_user_name is a 'none' ext_call, it doesn't store
    assert len(info.data) == 1


@mark.asyncio
async def test_loading_ext(loading_proxies: World):
    @ext_call("str")
    async def user_name(world: World, id: str) -> str:
        _ = world, id
        assert not "called"

    @ext_call("none")
    async def set_user_name(world: World, id: str, name: str) -> None:
        _ = world, id, name
        assert not "called"

    # hack but don't use app.store.store bc not world.is_new
    pair = loading_proxies.id, loading_proxies.runid
    info = loading_proxies.app.store._ongoing[pair].info
    info.data["user_name('hello')"] = 42.12, b"olleh"

    assert await user_name(loading_proxies, "hello") == "olleh"
    # essentially a no-op in a loading configuration
    await set_user_name(loading_proxies, "hello", "bonjour")


@mark.parametrize(
    "read_op",
    _fileops(
        lambda f: (f.read_bytes(), b"true"),
        lambda f: (f.read_text(), "true"),
        lambda f: (f.read_json(), True),
    ),
    ids=["read_bytes", "read_text", "read_json"],
)
def test_storing_file_read_ops(storing_proxies: World, tmp_path: StdPath, read_op: ...):
    thefile = tmp_path / "thefile"
    thefile.write_bytes(jsonn.dumps(True).encode())

    theproxyfile = storing_proxies.file(tmp_path / "thefile")
    actual, expected = read_op(theproxyfile)
    assert actual == expected

    # hack but don't use app.store.load bc world.is_new
    pair = storing_proxies.id, storing_proxies.runid
    info = storing_proxies.app.store._ongoing[pair].info
    assert info.data[str(thefile.absolute())][1] == b"true"


@mark.parametrize(
    "write_op",
    _fileops(
        lambda f: f.write_bytes(b"true"),
        lambda f: f.write_text("true"),
        lambda f: f.write_json(True),
    ),
    ids=["write_bytes", "write_text", "write_json"],
)
def test_storing_file_write_ops(
    storing_proxies: World, tmp_path: StdPath, write_op: ...
):
    thefile = tmp_path / "thefile"

    theproxyfile = storing_proxies.file(tmp_path / "thefile")
    write_op(theproxyfile)

    assert thefile.read_bytes() == b"true"


@mark.parametrize(
    "read_op",
    _fileops(
        lambda f: (f.read_bytes(), b"true"),
        lambda f: (f.read_text(), "true"),
        lambda f: (f.read_json(), True),
    ),
    ids=["read_bytes", "read_text", "read_json"],
)
def test_loading_file_read_ops(loading_proxies: World, tmp_path: StdPath, read_op: ...):
    thefile = tmp_path / "thefile"

    # ensure no data case behaves; the set of exceptions observed is wack:
    # lookup is the sane one, filenotfound is the cute one,
    # and stopiteration is my bad (see FIXME in store.base)
    with raises((LookupError, FileNotFoundError, StopIteration)):
        theproxyfile = loading_proxies.file(tmp_path / "thefile")
        read_op(theproxyfile)

    # hack but don't use app.store.store bc not world.is_new
    pair = loading_proxies.id, loading_proxies.runid
    info = loading_proxies.app.store._ongoing[pair].info
    info.data[str(thefile.absolute())] = 42.12, b"true"

    theproxyfile = loading_proxies.file(tmp_path / "thefile")
    actual, expected = read_op(theproxyfile)
    assert actual == expected


@mark.parametrize(
    "write_op",
    _fileops(
        lambda f: f.write_bytes(b"true"),
        lambda f: f.write_text("true"),
        lambda f: f.write_json(True),
    ),
    ids=["write_bytes", "write_text", "write_json"],
)
def test_loading_file_write_ops(
    loading_proxies: World, tmp_path: StdPath, write_op: ...
):
    # literally all just no-op so whatever
    theproxyfile = loading_proxies.file(tmp_path / "thefile")
    write_op(theproxyfile)


@mark.parametrize(
    "request_op",
    _webops(
        lambda w: (w.request_bytes("GET", "http://a.bc"), b"true"),
        lambda w: (w.request_text("GET", "http://a.bc"), "true"),
        lambda w: (w.request_json("GET", "http://a.bc"), True),
        lambda w: (w.request("GET", "http://a.bc"), ...),  # rem: doesn't store
    ),
    ids=["request_bytes", "request_text", "request_json", "request"],
)
@mark.asyncio
async def test_storing_web_request_ops(storing_proxies: World, request_op: ...):
    result = Mock()
    result.read = AsyncMock(return_value=b"true")
    RequestCtx = AsyncMock()
    RequestCtx.__aenter__.return_value = result
    instance = Mock()
    instance.request.return_value = RequestCtx
    instance.raise_for_status = False
    instance.close = AsyncMock()
    with patch("aiohttp.ClientSession", Mock(return_value=instance)):

        actual, expected = request_op(storing_proxies.web)
        if expected is ...:  # special case for non-tracking `request()` (see paramz)
            assert await actual is None
            return
        assert await actual == expected

        # hack but don't use app.store.load bc world.is_new
        pair = storing_proxies.id, storing_proxies.runid
        info = storing_proxies.app.store._ongoing[pair].info
        assert info.data["GET http://a.bc"][1] == b"true"


@mark.asyncio
async def test_loading_web_request_raise_for_status(storing_proxies: World):
    result = Mock()
    result.read = AsyncMock(return_value=b"true")
    RequestCtx = AsyncMock()
    RequestCtx.__aenter__.return_value = result
    instance = Mock()
    instance.request.return_value = RequestCtx
    instance.raise_for_status = False
    instance.close = AsyncMock()
    with patch("aiohttp.ClientSession", Mock(return_value=instance)):

        async def runtime_error(_: ...):
            raise RuntimeError

        with raises(RuntimeError):
            await storing_proxies.web.request_bytes(
                "GET", "http://a.bc", raise_for_status=runtime_error
            )

        # hack but don't use app.store.load bc world.is_new
        pair = storing_proxies.id, storing_proxies.runid
        info = storing_proxies.app.store._ongoing[pair].info
        assert info.data["GET http://a.bc"][1] == b"true"


@mark.parametrize(
    "request_op",
    _webops(
        lambda w: (w.request_bytes("GET", "http://a.bc"), b"true"),
        lambda w: (w.request_text("GET", "http://a.bc"), "true"),
        lambda w: (w.request_json("GET", "http://a.bc"), True),
        lambda w: (w.request("GET", "http://a.bc"), ...),  # rem: doesn't store
    ),
    ids=["request_bytes", "request_text", "request_json", "request"],
)
@mark.asyncio
async def test_loading_web_request_ops(loading_proxies: World, request_op: ...):
    actual, expected = request_op(loading_proxies.web)
    if expected is ...:  # special case for non-tracking `request()` (see paramz)
        await actual
    else:
        # ensure the no data case behaves; raises within coro so RuntimeError
        with raises(RuntimeError):
            await actual

    # hack but don't use app.store.store bc not world.is_new
    pair = loading_proxies.id, loading_proxies.runid
    info = loading_proxies.app.store._ongoing[pair].info
    info.data["GET http://a.bc"] = 42.12, b"true"

    actual, expected = request_op(loading_proxies.web)
    if expected is ...:  # special case for non-tracking `request()`
        assert await actual is None
        return
    assert await actual == expected
