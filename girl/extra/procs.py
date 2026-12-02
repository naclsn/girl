"""A collection of managment procs."""

from __future__ import annotations

import asyncio
import importlib
import sys
from codeop import compile_command
from collections import ChainMap
from collections.abc import Awaitable
from collections.abc import Coroutine
from collections.abc import Iterable
from datetime import datetime
from fnmatch import fnmatchcase
from functools import wraps
from inspect import isasyncgenfunction
from inspect import iscoroutinefunction
from io import TextIOBase
from io import UnsupportedOperation
from logging import getLogger
from pathlib import Path as StdPath
from pathlib import PurePath
from pdb import Pdb
from pydoc import Helper
from traceback import format_exception
from typing import IO
from typing import Any
from typing import Callable
from typing import TypedDict
from typing import TypeVar
from typing import override

from ..app import App
from ..proxy.file import LoadingFileProxy
from ..proxy.web import LoadingWebProxy
from ..store.base import SearchTagSets
from ..world import World

_logger = getLogger(__name__)

_Afn_ = TypeVar("_Afn_", bound=Callable[..., Awaitable[object]])
_known_procs = set[str]()


def _proc(rfn: _Afn_) -> _Afn_:
    @wraps(rfn)
    async def wfn(*a: ..., app: App | None = None, io: Interact | None = None):
        ka = dict[str, object]()
        if "app" in rfn.__annotations__:
            ka["app"] = app
        if "io" in rfn.__annotations__:
            ka["io"] = io
        return await rfn(*a, **ka)

    setattr(wfn, "_is_proc", True)
    _known_procs.add(rfn.__name__)
    r: ... = wfn
    return r


def known_procs():
    return set(_known_procs)


_T_ = TypeVar("_T_")


class Interact(TextIOBase, IO[str]):
    r"""Helper to bridge sync/async IOs.

    An :class:`Interact` instance is a pimpl-style read/write file-like
    object which can be used either sync or async.

    At creation the instance stores the current thread's event loop.
    Sync ops are delegated back to this loop, respectively:

    - :meth:`sync`
    - :meth:`readline`
    - :meth:`flush`

    These methods should never be called in the same thread the object
    was created in. Otherwise it is a deadlock which should be detected
    and raise :class:`BlockingIOError`.

    The pimpl may not actually provide write capabilities. However,
    calling :meth:`write`/:meth:`flush`/:meth:`drain` will not raise
    :class:`UnsupportedOperation` but just do nothing. :meth:`writable`
    will correctly report whether write is provided.

    Example::

        async def abreadline(): return input().encode() + b"\n"
        async def abwriteflush(b: bytes): print(b.decode(), end="")

        io = Interact(abreadline, abwriteflush)
    """

    def __init__(
        self,
        abreadline: Callable[[], Coroutine[Any, Any, bytes]],
        abwriteflush: Callable[[bytes], Coroutine[Any, Any, None]] | None,
    ):
        self.abreadline = abreadline
        self.abwriteflush = abwriteflush
        self._buf = bytearray()
        self._loop = asyncio.get_event_loop()

    # impl in _IOBase will flush() uncontrollably which may deadlock
    # if io is being dropped, stream might be closed anyways ie just don't
    @override
    def __del__(self): ...

    def sync(self, co: Coroutine[Any, Any, _T_], /, timeout: float | None = None):
        """delegates to _loop: don't call on same thread as it was created

        :param:`co` being an arbitrary coroutine, it could further down
        be invoking the current thread's loop. This deadlock will not be
        explicitely detected here.
        """
        try:
            if asyncio.get_running_loop() is self._loop:
                co.close()
                raise BlockingIOError("operation would deadlock the thread")
        except RuntimeError:
            pass  # no loop means all good
        return asyncio.run_coroutine_threadsafe(co, self._loop).result(timeout)

    @override
    def readable(self):
        return True

    @override
    def readline(self, size: int = -1):
        "delegates to _loop: don't call on same thread as it was created"
        if -1 != size:
            raise UnsupportedOperation
        try:
            return self.sync(self.abreadline()).decode()
        except ConnectionError:
            return ""

    async def areadline(self):
        try:
            return (await self.abreadline()).decode()
        except ConnectionError:
            return ""

    @override
    def writable(self):
        return self.abwriteflush is not None

    @override
    def write(self, s: str):
        "sync and async safe (only writes to internal buffer)"
        if self.abwriteflush:
            self._buf.extend(s.encode())
            return len(s)
        return 0

    @override
    def writelines(self, lines: Iterable[str]):
        "sync and async safe (only writes to internal buffer)"
        return super().writelines(lines)

    @override
    def flush(self):
        "delegates to _loop: don't call on same thread as it was created"
        try:
            self.sync(self.drain())
        except ConnectionError:
            pass

    async def drain(self):
        if self.abwriteflush and self._buf:
            await self.abwriteflush(bytes(self._buf))
            self._buf.clear()


@_proc
async def a(a: str, n: int = 1, /):
    """Simply echo back 'coucou' and the first argument repeated
    second argument times, mostly a debugging/testing thingy."""
    return "coucou " + a * n


@_proc
async def interact(*, app: App, io: Interact):
    """Interact with the runtime through a fully capable python shell."""
    io.write("*interactive*\n")

    help = Helper(input=io, output=io)  # (default help tries to pager)
    globs = {"app": app, "io": io, "help": help, "since": datetime.now()}
    while ...:
        try:
            io.write(">>> ")
            await io.drain()
            src = await io.areadline()
            if "" == src:  # EOF condition for 'readline'
                return  # assume we can't write anymore, skip closing message

            try:
                sym = "eval"
                co = compile_command(src, symbol=sym)
            except SyntaxError:  # not an expression, maybe statement
                sym = "exec"
                co = compile_command(src, symbol=sym)
            if co is None:  # partial source; requires more
                while ...:
                    io.write("... ")
                    await io.drain()
                    l = await io.areadline()
                    if "" == l:  # EOF condition for 'readline'
                        return  # assume we can't write anymore, skip closing message
                    if "\n" == l:
                        break
                    src += l
                co = compile_command(src, symbol=sym)

        except ConnectionError:
            return  # assume we can't write anymore, skip closing message
        except SyntaxError as exc:
            io.writelines(format_exception(exc, limit=0, chain=False))
            await io.drain()
            continue

        def usercode():
            assert co
            # i/o/e replace is within the sync function so that it's
            # atomic from async perspective (t'is a minimal measure i
            # mean stuff may still be inadvertently sent to io when
            # it should have gone to original i/o/e... probly idc)
            ioe = sys.stdin, sys.stdout, sys.stderr
            sys.stdin = sys.stdout = sys.stderr = io
            try:
                return eval(co, globs)
            finally:
                sys.stdin, sys.stdout, sys.stderr = ioe

        try:
            # user code is sent to a thread jic it uses sync interfaces (eg io)
            r = await asyncio.to_thread(usercode)
            if r is not None:
                io.write(repr(r) + "\n")
                await io.drain()
                globs["_"] = r
        except SystemExit:
            break
        except ConnectionError:
            return  # assume we can't write anymore, skip closing message
        except BaseException as exc:
            io.writelines(format_exception(exc))
            await io.drain()

    try:
        io.write(f"now exiting interact...\n")
        await io.drain()
    except ConnectionError:
        pass  # can happen eg at shutdown, all good


@_proc
async def lshandlers(filt: str = "all:*", /, *, app: App):
    """List matching registed handlers.

    :param:`filt` is of the form ``<event-type>:<glob-pat>``.
    Known values for ``<event-type>`` are:

    - all
    - cron
    - file
    - web
    """
    kind, found, pat = filt.partition(":")
    if not found:
        kind, pat = "all", filt
    return sorted(
        id
        for id in {
            *(app.cron.handlers() if kind in {"all", "cron"} else ()),
            *(app.file.handlers() if kind in {"all", "file"} else ()),
            *(app.web.handlers() if kind in {"all", "web"} else ()),
        }
        if fnmatchcase(id, pat)
    )


class SearchTagSetsPlain_(TypedDict):
    all: list[str]
    any: list[str]
    none: list[str]


@_proc
async def lsevents(
    filt: str = "all:*",
    min_ts: float | str | datetime = 0,
    max_ts: float | str | datetime = 10e10,
    # TODO: SearchTagSetsPlain_ | SearchTagSets
    any_tag: set[str] | list[str] | None = None,
    /,
    *,
    app: App,
):
    """List matching event run.

    The results are :class:`RunInfoPartial` (contains no ``data``).
    See :meth:`girl.store.base.listruns`.
    """
    if isinstance(min_ts, str):
        min_ts = datetime.fromisoformat(min_ts)
    if isinstance(min_ts, datetime):
        min_ts = min_ts.timestamp()
    if isinstance(max_ts, str):
        max_ts = datetime.fromisoformat(max_ts)
    if isinstance(max_ts, datetime):
        max_ts = max_ts.timestamp()
    if max_ts <= min_ts:
        raise ValueError(f"broken timestamp range: {max_ts} <= {min_ts}")
    return {
        id: await app.store.listruns(
            id,
            min_ts=min_ts,
            max_ts=max_ts,
            any_tag={t.strip() for t in any_tag or () if t.strip()},
        )
        for id in await lshandlers(filt, app=app)
    }


@_proc
async def lsdata(runid: str, /, *, app: App):
    """Obtain all data for a specific run.

    See :meth:`girl.store.base.loadrun`.
    """
    return await app.store.loadrun(runid)


@_proc
async def lstags(*, app: App):
    """List all known tags (according to the backing store)."""
    return await app.store.knowntags()


@_proc
async def pdbrun(
    id: str,
    runid: str | None = None,
    /,
    *,
    app: App,
    io: Interact,
):
    """Run the run under a fully capable PDB."""

    for ev in (app.cron, app.file, app.web):
        if id in ev.handlers():
            fn = ev.handler(id)
            break
    else:
        raise ValueError(f"event handler for {id!r} not found")

    class _HackHack(Pdb):
        __globs = {"app": app, "io": io, "since": datetime.now()}
        use_rawinput = False

        @override
        def _getval(self, arg: str):
            # put _under_ f_globals (i think that's better? idk)
            assert self.curframe
            globaler: ... = ChainMap(self.curframe.f_globals, self.__globs)
            try:
                return eval(arg, globaler, self.curframe.f_locals)
            except:
                getattr(self, "_error_exc", lambda: None)()
                raise

    def inner():
        "this gets sent to an isolated thread.."

        async def innermore():
            "..which gets its own loop so it can have its own async stuff"
            async with World(
                app,
                id,
                runid=runid,
                file_class=LoadingFileProxy,
                web_class=LoadingWebProxy,
            ) as world:
                ar: ... = ev.args_from_store(world)
                # note that sys.stdioe **isn't** switched for io!
                d = _HackHack(stdin=io, stdout=io)

                try:
                    if isasyncgenfunction(fn):
                        d.set_trace()
                        async for _ in fn(*ar):
                            ...
                    elif iscoroutinefunction(fn):
                        d.set_trace()
                        await fn(*ar)
                    else:
                        assert not "reachable"
                except SystemExit, ConnectionError:
                    return

        # because the `io: Interact` will be used sync by Pdb, it will ask for tasks
        # to be ran on the main thread (which is where its connection was created
        # anyways); the whole thing needs to have its own thread with its own loop

        asyncio.run(innermore())  # its own loop

    await asyncio.to_thread(inner)  # its own thread


@_proc
async def reloadevent(id: str, /, *, app: App):
    """Re-imports a handler and replace it.

    If this sounds like jank, it's because it likely is;
    do it if you really want and you're feeling lucky, kid.
    """

    for ev in (app.cron, app.file, app.web):
        if id in ev.handlers():
            fn = ev.handler(id)
            break
    else:
        raise ValueError(f"event handler for {id!r} not found")

    fn = getattr(importlib.reload(importlib.import_module(fn.__module__)), fn.__name__)

    # there's intentionally no official public api to mess with these...
    match ev:
        case app.cron:
            sched, _ = ev._handlers.pop(id)
            ev._handlers[id] = (sched, fn)
        case app.file:
            ev._handlers[id] = fn
        case app.web:
            wrapper, _ = ev._handlers.pop(id)
            setattr(wrapper, "__wrapped__", fn)
            ev._handlers[id] = (wrapper, fn)
        case _:
            assert not "reachable"
