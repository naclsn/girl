"""
Usage::

    from girl import extra
    app.file.event(Path(__file__).parent, "shell")(extra.shell)
    app.web.event("localhost:8080", "GET", "/shell")(extra.shell)

See the documentation of :func:`shell` directly.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Container
from collections.abc import Iterable
from logging import getLogger
from pathlib import PurePath
from typing import Literal
from typing import overload

from aiohttp import WSMsgType
from aiohttp import web

from ..app import App
from ..events.file import Path
from ..events.web import Request
from ..world import World
from . import procs
from .procs import Interact

_logger = getLogger(__name__)


@overload
async def shell(world: World, req: Request, /) -> web.StreamResponse: ...
@overload
async def shell(world: World, file: Path, /) -> None: ...


async def shell(world: World, arg: Request | Path, /) -> web.StreamResponse | None:
    """Shorthand (retro compat). See :class:`Shell` instead."""
    # passing `None` is an undocument retro compatibility hack for convenience
    o = Shell(None)  # pyright: ignore[reportArgumentType]
    if isinstance(arg, Request):
        return await o._websocket(world, arg)
    elif isinstance(arg, Path):
        return await o._file(world, arg)


class Shell:
    """A shell, sure.

    This can be used to expose a shell accessible through various means:

    - with file events create a socket/FIFO/.. and talk through it
    - with web events use a web socket to talk

    Of course through a FIFO you are interacting blind (no response).
    Commands are sent one per line/msg as JSON lists: the first item
    of the list is a string identifying the procedure to call, the
    reste are arguments. The response is also a JSON on a single line
    which content depends on the procedure called.

    For example::

        nc -Ul ./shell
        # or
        socat UNIX-LISTEN:./shell READLINE
        # then
        ["interact"]
        >>>

    By default it exposes all procedures in :mod:`extra.procs`, some of
    which can be powerfull and potentially destructive. Allowed procs
    can be controlled with ``allow_set``/``deny_set``.
    """

    __slots__ = ("_procs", "_tags", "_file_means")

    def __init__(
        self,
        app: App,
        /,
        *,
        tags: Iterable[str] = (),
        # these two in combination represent a set of enabled procedures
        # (from :mod:`procs`) which can be used from a live shell; the
        # value ``"__all__"`` is expanded to all available named then
        # the resulting set is ``allow_set - deny_set`` (unknown names
        # are silently ignored)
        allow_set: Iterable[str] = ("__all__",),
        deny_set: Iterable[str] = (),
        # enable reacting on web events
        websocket_bind: str | PurePath | None = None,
        # if websocket_bind is given, this must be specified;
        # a websocket can then be opened at this endpoint
        websocket_subpath: str | None = None,
        # enable reacting on file events
        file_dirpath: str | PurePath | None = None,
        # if file_dirpath is given, this must be specified;
        # files matching this glob within dirpath will be ack
        file_glob: str | None = None,
        # if file_path is given, these means will be available;
        # note that only socket is bi-directional of course
        file_means: Container[Literal["socket", "fifo", "plain"]] = {
            "socket",
            "fifo",
        },  # pyright: ignore[reportCallInDefaultInitializer]
    ):
        every = procs.known_procs()
        allow = set(allow_set)
        if "__all__" in allow:
            allow.remove("__all__")
            allow.update(every)
        deny = set(deny_set)
        if "__all__" in deny:
            deny.remove("__all__")
            deny.update(every)
        self._procs = (allow - deny) & every
        self._tags = set(tags)

        self._file_means = file_means
        # passing `None` is an undocument retro compatibility hack for convenience
        if app is None:  # pyright: ignore[reportUnnecessaryComparison]
            return  # pyright: ignore[reportUnreachable]

        if websocket_bind:
            if not websocket_subpath:
                raise TypeError("missing required argument 'websocket_subpath'")
            app.web.event(websocket_bind, "GET", websocket_subpath)(self._websocket)

        if file_dirpath:
            if not file_glob:
                raise TypeError("missing required argument 'file_glob'")
            if not file_means:
                raise ValueError("reacting to file event but no mean left")
            app.file.event(file_dirpath, file_glob)(self._file)

    async def _rpc(self, req: str, app: App, io: Interact) -> object:
        rpc: list[str] = json.loads(req)
        name, *args = rpc
        if name not in self._procs:
            return f"method unknown or not allowed: {name!r}"
        else:
            return await getattr(procs, name)(*args, app=app, io=io)

    async def _websocket(self, world: World, req: Request) -> web.StreamResponse:
        world.tag(*self._tags)
        res = web.WebSocketResponse()
        assert req._req, "not a real request? (crafted or replayed?)"
        await res.prepare(req._req)
        _logger.info("websocket connection established")

        try:
            io = Interact(res.receive_bytes, res.send_bytes)
            async for msg in res:
                match msg.type:
                    case WSMsgType.TEXT | WSMsgType.BINARY:
                        ans = await self._rpc(str(msg.data), world.app, io)
                        await res.send_json(ans)
                    case WSMsgType.ERROR:
                        _logger.warning("websocket exception %s", res.exception())
                    case _:
                        pass

        finally:
            await res.close()

        _logger.info("websocket connection terminated")
        return res

    async def _file(self, world: World, file: Path) -> None:
        world.tag(*self._tags)
        if "socket" in self._file_means and file.raw.is_socket():
            try:
                r, w = await asyncio.open_unix_connection(file)
            finally:
                file.raw.unlink()
            _logger.info("unix socket connection established")

            io = Interact(r.readline, lambda data: w.write(data) or w.drain())
            try:
                async for line in r:
                    ans = await self._rpc(line.decode().strip(), world.app, io)
                    w.write(f"{json.dumps(ans)}\n".encode())
                    await w.drain()

            finally:
                w.close()
            _logger.info("unix socket connection terminated")

        elif (
            "fifo" in self._file_means
            and file.raw.is_fifo()
            or "plain" in self._file_means
            and file.raw.is_file()
        ):
            try:
                pipe = file.raw.open()
                r = asyncio.StreamReader()
                f = lambda: asyncio.StreamReaderProtocol(r)
                transport, _ = await asyncio.get_event_loop().connect_read_pipe(f, pipe)
                _logger.info("shell commands through fifo")
            finally:
                file.raw.unlink()

            ix = Interact(r.readline, None)
            try:
                async for line in r:
                    ans = await self._rpc(line.decode().strip(), world.app, ix)
                    _logger.info("query: %s, ans: %s", line.strip(), ans)

            finally:
                _logger.info("shell commands through fifo done")
                transport.close()
                pipe.close()

        else:
            _logger.info(
                "unsupported shell file type %s %s, available means: %s",
                file,
                file.raw.stat(),
                self._file_means,
            )
            file.raw.unlink()
