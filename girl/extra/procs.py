"""A collection of managment procs."""

import asyncio
import sys
from codeop import compile_command
from collections.abc import Awaitable
from collections.abc import Coroutine
from collections.abc import Iterable
from datetime import datetime
from fnmatch import fnmatchcase
from functools import wraps
from io import TextIOBase
from io import UnsupportedOperation
from logging import getLogger
from pdb import Pdb
from pydoc import Helper
from traceback import format_exception
from typing import IO
from typing import Any
from typing import Callable
from typing import TypeVar

from ..app import App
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
    """Helper to bridge sync/async IOs.

    An :class:`Interact` instance is a pimpl-style read/write file-like
    object which can be used either async or sync.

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

    def sync(
        self,
        co: Coroutine[Any, Any, _T_],
        /,
        timeout: float | None = None,
    ):
        """delegates to _loop: don't call on same thread as it was created

        :param:`co` being an arbitrary coroutine, it could further down
        be invoking the current thread's loop. This deadlock will not be
        explicitely detected here.
        """
        if asyncio.get_event_loop() is self._loop:
            raise BlockingIOError("operation would deadlock the thread")
        return asyncio.run_coroutine_threadsafe(co, self._loop).result(timeout)

    def readable(self):
        return True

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

    def writable(self):
        return self.abwriteflush is not None

    def write(self, s: str):
        "sync and async safe (only writes to internal buffer)"
        if self.abwriteflush:
            self._buf.extend(s.encode())
            return len(s)
        return 0

    def writelines(self, lines: Iterable[str]):
        return super(TextIOBase).writelines(lines)

    def flush(self):
        "delegates to _loop: don't call on same thread as it was created"
        try:
            self.sync(self.drain())
        except ConnectionError:
            pass

    async def drain(self):
        if self.abwriteflush:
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
    locs = {"now": datetime.now()}
    globs = {"app": app, "io": io, "help": help}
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

        except EOFError, ConnectionError:
            return  # assume we can't write anymore, skip closing message
        except SyntaxError as exc:
            io.writelines(format_exception(exc))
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
                return eval(co, locs, globs)
            finally:
                sys.stdin, sys.stdout, sys.stderr = ioe

        try:
            # user code is sent to a thread jic
            r = await asyncio.to_thread(usercode)
            if r is not None:
                io.write(repr(r) + "\n")
                await io.drain()
                locs["_"] = r
        except SystemExit:
            break
        except BaseException as exc:
            io.writelines(format_exception(exc))
            await io.drain()

    io.write(f"now exiting interact...\n")
    await io.drain()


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


@_proc
async def lsevents(
    filt: str = "all:*",
    min_ts: float | str | datetime = 0,
    max_ts: float | str | datetime = 10e10,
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


class _RawPdb:
    """random jank implementing :class:`world.PacifierLike`"""

    def __init__(self, io: Interact):
        self._io = io

    def _breakpoint(self, *, header: str | None = None):
        d = Pdb(stdin=self._io, stdout=self._io)
        d.use_rawinput = False
        if header:
            d.message(header)
        """ disabled for now, not sure what i want of it...
        # search for a user-code frame so it's not jarring to debug
        f = sys._getframe()
        while f and str(f.f_globals["__name__"]).startswith("girl."):
            f = f.f_back
        # if we went as far back as to hit the `asyncio.run(innermost)`
        # then it means we didn't even reach into the user function yet
        # (eg. `loading`s to re-assemble the `events.web.Request` object)
        if f and str(f.f_globals["__name__"]).startswith("asyncio."):
            # at minima be outside of the pacifier but xxx don't like it
            f = sys._getframe().f_back.f_back
        '''"""
        f = sys._getframe(2)  # '''
        d.set_trace(f)

    def storing(self, _world: "World", key: str, ts: float, _data: bytes):
        self._breakpoint(header=f"storing {key} @{ts}")

    def loading(self, _world: "World", key: str, ts: float, data: bytes) -> bytes:
        self._breakpoint(header=f"loading {key} @{ts}")
        return data

    def performing(
        self,
        world: "World",
        fn: Callable[..., object],
        *args: ...,
        **kwargs: ...,
    ):
        self._breakpoint(header=f"performing {fn!r}")
        world._pacifier = None
        r = fn(*args, **kwargs)
        world._pacifier = self
        return r


@_proc
async def pdbevent(
    id: str,
    runid: str | None = None,
    payload: bytes | str | None = None,
    /,
    *,
    app: App,
    io: Interact,
):
    """Run the run, invoking a fully capable PDB before each operation.

    Only provide one of :param:`runid` or :param:`payload`, not both.
    """
    # effectively this is the "is new (xor) has payload" check
    if runid is None != payload is None:
        raise ValueError("cannot have both 'runid' and 'payload', must have one")

    for ev in (app.cron, app.file, app.web):
        if id in ev.handlers():
            handler = ev.handler(id)
            break
    else:
        raise ValueError(f"event handler for {id!r} not found")

    if runid is None and not isinstance(payload, bytes):
        payload = payload.encode() if payload else b""
    assert payload is None or isinstance(payload, bytes)

    def inner():
        "this gets sent to an isolated thread.."

        async def innermore():
            "..which gets its own loop so it can have its own async stuff"
            async with World(app, id, _RawPdb(io), runid=runid) as world:
                await handler.fake(world, payload)

        # the `io: Interact` will still ask for tasks to be ran on the main thread
        # (which is where its connection was created anyways); so when doing eg a
        # `readline`, this_thread's loop will wait on the top-level task and its
        # chain of dependencies which will block on said `readline` which sent a
        # task for the main thread's loop to handle; it also means that pacifier
        # can now be written sync to the condition that it does't send to main loop
        # a task that may itself send something to main loop (..?)
        # ---
        # reasonably, i could send just the `_breakpoint` method to be on a different
        # thread (kinda like how `interact` only send user code), but idk pdb usage
        # is kinda janky enough already to not have to hop thread too often so the
        # whole run is sent to its own thread
        asyncio.run(innermore())

    await asyncio.to_thread(inner)
