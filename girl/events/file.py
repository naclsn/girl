from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable
from fnmatch import fnmatch
from logging import getLogger
from pathlib import Path as StdPath
from pathlib import PurePath
from typing import TYPE_CHECKING
from typing import override

from asyncinotify import Inotify
from asyncinotify import Mask
from asyncinotify import Watch

if TYPE_CHECKING:  # pragma: no cover
    from ..app import App

from .. import world
from ..proxy import file
from .base import AlreadyObservedError
from .base import EventsBase

_logger = getLogger(__name__)


# - Having only CREATE can/will trigger too early (not done writing yet).
# - Having only CLOSE_WRITE misses eg fifo/socket (never closed until used).
# - Having CREATE + CLOSE_WRITE creates double-events.
# So we have both but we test for file type; only regular files call handler
# on CLOSE_WRITE, other (in fifo/socket/symlink/dir/dev..) on CREATE.
_MASK = Mask.CREATE | Mask.CLOSE_WRITE | Mask.EXCL_UNLINK | Mask.ONLYDIR
type _PatAndId_ = tuple[str, str]

Path = file._ProxyPath


class EventsFile(EventsBase[Awaitable[None], Path]):
    """Event engine watching files."""

    def __init__(self, app: App):
        self._app = app
        self._handlers = dict[str, tuple[__class__.Handler_, __class__.C_]]()

        self._inotify: Inotify | None = None
        self._watched = defaultdict[Watch, list[_PatAndId_]](list)

    @override
    def summary(self):
        txt = ""
        watch = list = None
        for watch, list in self._watched.items():
            txt += f"Watching {watch.path}:\n"
            for pat, id in list:
                txt += f"    {pat} {self._handlers[id]}\n"
        return txt

    @override
    def event(self, dirname: str | PurePath, fileglob: str):
        """Register a function to be called when a file changes.

        Regular files cause trigger when closed after it having been
        opened for writing (:attr:`asyncinotify.Mask.CLOSE_WRITE`).

        So as to work with fifos/sockets, these nodes cause trigger
        when created (:attr:`asyncinotify.Mask.CREATE`).

        When multiples handlers are registered in a way that they
        trigger for a same file, they will be started in an unspecified
        order and execute asynchronously.
        """
        # need to hackishly elevate to path just to absolute and test is_dir
        dirname = StdPath(dirname).absolute()
        if not dirname.is_dir():
            raise NotADirectoryError(dirname)
        dirname = PurePath(dirname)

        id = f"{dirname}/{fileglob}"
        conf: __class__.C_ = (dirname, fileglob), {}

        def adder[F: __class__.Handler_](fn: F) -> F:
            if id in self._handlers:
                raise AlreadyObservedError(__class__, id)

            if self._inotify is None:
                self._inotify = Inotify()

            search = (watch for watch in self._watched if dirname == watch.path)
            watch = next(search, None) or self._inotify.add_watch(dirname, _MASK)
            self._watched[watch].append((fileglob, id))
            self._handlers[id] = (fn, conf)
            return fn

        return adder

    @override
    def handlers(self):
        return set(self._handlers)

    @override
    def handler(self, id: str):
        return self._handlers[id][0]

    @override
    def handler_conf(self, id: str):
        return self._handlers[id][1]

    @override
    def args_from_store(self, world: world.World):
        return world, world.file(world.app.store.load(world, "*path*").decode())

    @override
    def args_from_data(self, world: world.World, path: str | PurePath):
        return world, world.file(path)

    async def _task_make(self, id: str, fn: EventsFile.Handler_, path: StdPath):
        async with world.World(self._app, id) as w:
            _logger.debug(f"File event with {w!r}")
            pathh = w.file(path.absolute())
            w.app.store.store(w, "*path*", bytes(pathh))
            await fn(w, pathh)

    def _task_done(self, task: asyncio.Task[None]):
        self._running.remove(task)
        if task.cancelled():
            return
        if e := task.exception():
            _logger.error("Task %s raised an exception:", task, exc_info=e)

    async def _loop(self):
        """The core task for this engine (implementation detail).

        See :class:`asyncinotify.Inotify`. There's not much else to say.
        """
        if self._inotify is None:
            return

        self._running = set[asyncio.Task[None]]()

        try:
            watch = list = None
            for watch, list in self._watched.items():
                _logger.info(f"Watching {watch.path}:")
                for pat, id in list:
                    _logger.info(f"    {pat} {self._handlers[id]}")
            del watch, list

            async for event in self._inotify:
                if event.watch is None or event.path is None or event.name is None:
                    continue
                # see comment above `_MASK` as to why these checks
                reg = event.path.is_file() and not event.path.is_symlink()
                if event.mask & Mask.CREATE if reg else event.mask & Mask.CLOSE_WRITE:
                    _logger.debug(f"Skipping {event.path} because {repr(event.mask)}")
                    continue

                # there could be multiple handlers matching
                # (eg './a.*' and './*.b' for './a.b')
                for pat, id in self._watched[event.watch]:
                    if fnmatch(str(event.name), pat):
                        fn = self._handlers[id]
                        task = asyncio.create_task(self._task_make(id, fn, event.path))
                        self._running.add(task)
                        task.add_done_callback(self._task_done)

        except (KeyboardInterrupt, asyncio.CancelledError):
            pass

        finally:
            await asyncio.gather(*(t for t in self._running if t.cancel()))
            self._inotify.close()

    @override
    async def __aenter__(self):
        self._task = asyncio.create_task(self._loop())
        return self

    @override
    async def __aexit__(self, *_):
        self._task.cancel()
        await self._task
