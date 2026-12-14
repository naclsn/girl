from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Sequence
from logging import getLogger
from typing import TypedDict
from typing import override

import aiohttp
import aiohttp.abc
import aiohttp.typedefs

from .events import cron
from .events import file
from .events import web
from .gbits import Hook
from .store import base

_logger = getLogger(__name__)


class _AppHook[*P](Hook[None, "App", *P]):
    """Hook system for events on :class:`App`, see :class:`_AppHooks`."""

    __slots__ = ("name",)

    def __init__(self, name: str):
        super().__init__()
        self.name = name

    @override
    async def trigger(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, app: App, *ar: *P, timeout: float | None | ellipsis = ...
    ):
        try:
            if timeout is ...:
                s = app.settings.get("hook_triggers_timeouts", 5)
                timeout = s.get(self.name) if isinstance(s, dict) else s
            async with asyncio.timeout(timeout):
                res, *_ = await super().trigger(app, *ar)
            for cb, e in res.items():
                if isinstance(e, BaseException):
                    _logger.error(f"in hook {self.name!r} callback {cb!r}", exc_info=e)
        except TimeoutError:
            _logger.error(f"hook {self.name!r} timed out ({timeout}s)")


class _AppHooks:
    """The set of hook :class:`App` invokes.

    These names are meant to be used as decorator to callback functions:

    - @ :attr:`start`
    - @ :attr:`status`
    - @ :attr:`submit`
    - @ :attr:`stop`
    """

    def __init__(self):
        self.start = _AppHook[*()]("start")
        """Triggered when the app starts, after @ :meth:`App.ready`;
        contrary to @ :meth:`App.ready`, exceptions are ignored and
        event engines are started and already accepting events.
        """
        self.status = _AppHook[*()]("status")
        """Triggered every ``status_report_hours``, after introspective
        free-form logging in :meth:`_status`.
        """
        self.submit = _AppHook[str, str, float, set[str]]("submit")
        """Triggered when finishing a "real event" run, after storage.
        The arguments are the id, runid, timestamp and set of tags.
        """
        self.stop = _AppHook[*()]("stop")
        """Triggered when the app stops, before stopping events."""


class _AppSettings_WorldWeb(TypedDict, total=False):
    """See :class:`aiohttp.ClientSession`."""

    cookies: aiohttp.typedefs.LooseCookies
    headers: aiohttp.typedefs.LooseHeaders
    proxy: aiohttp.typedefs.StrOrURL
    proxy_auth: aiohttp.BasicAuth
    skip_auto_headers: Iterable[str]
    auth: aiohttp.BasicAuth
    json_serialize: aiohttp.typedefs.JSONEncoder
    cookie_jar: aiohttp.abc.AbstractCookieJar
    raise_for_status: bool | Callable[[aiohttp.ClientResponse], Awaitable[None]]
    read_timeout: float
    conn_timeout: float
    ssl_shutdown_timeout: float
    auto_decompress: bool
    trust_env: bool
    requote_redirect_url: bool
    trace_configs: list[aiohttp.TraceConfig]
    read_bufsize: int
    max_line_size: int
    max_field_size: int
    middlewares: Sequence[aiohttp.ClientMiddlewareType]


class _AppSettings(TypedDict, total=False):
    """Settings for various parts of an :class:`App`."""

    world_web: _AppSettings_WorldWeb
    """This is passed to :class:`aiohttp.ClientSession`."""
    slug_pattern: str | int
    """This is passed to :func:`coolname.generate_slug`."""
    tag_max_len: int
    """Max acceptable length for tags, defaults to 40."""
    status_report_hours: int
    """Print a free-form status report approx. every so often (default 24)."""
    hook_triggers_timeouts: float | None | dict[str, float | None]
    """Enforce a timeout onto hooks globally or individually (default 5s)."""


class App:
    """The central orchestration class.

    This class centralizes the settings, data store and event engines.
    Event handlers are to be registered through one of these:

    - :attr:`cron` (:class:`EventsCron`)
    - :attr:`file` (:class:`EventsFile`)
    - :attr:`web` (:class:`EventsWeb`)

    The life-cycle of an app is implemented by :meth:`__call__` as follow:

    1. the store is started;
    2. @ :meth:`ready` handlers are ran;
    3. the various event engines are started;
    4. runtime (events are served to handlers and run data stored);
    5. on interruption/termination, all stops in reverse order.

    (Hooks have been omitted.)
    """

    def __init__(self, store: base.Store, app_settings: _AppSettings | None = None):
        self.hook = _AppHooks()
        self.store = store
        """Backing store for past runs' data."""
        self.cron = cron.EventsCron(self)
        """The :class:`EventsCron` event engine."""
        self.file = file.EventsFile(self)
        """The :class:`EventsFile` event engine."""
        self.web = web.EventsWeb(self)
        """The :class:`EventsWeb` event engine."""
        self._readies = set[Callable[[], Awaitable[None]]]()
        self.settings = app_settings or {}

    def summary(self) -> str:  # pragma: no cover
        """Free-form summary of events with registered handlers."""
        return self.cron.summary() + self.file.summary() + self.web.summary()

    def ready(self, cb: Callable[[], Awaitable[None]]):  # pragma: no cover
        """Special event (decorator) for when the app is getting ready.

        These are invoked right after starting the store, before the
        event engines. In particular, no events are accepted still and
        an exception at this point aborts everything.
        """
        self._readies.add(cb)
        return cb

    async def _status(self):  # pragma: no cover
        """Free-form summary of the runtime.

        This is of course not sufficient for monitoring."""
        try:
            with open("/proc/self/status") as st:
                status = dict(ln.split(":", 1) for ln in st)
        except BaseException as e:
            _logger.warning("cannot read /proc/self/status", exc_info=e)
            return

        _logger.info("status:")
        for n in "VmPeak", "VmSize", "Threads":
            _logger.info(f"    {n}: {status.get(n, '?').strip()}")

        backend = self.store._backend
        try:
            _logger.info(f"    {type(backend).__name__}: {await backend.status()}")
        except BaseException as e:
            _logger.warning("cannot get store `backend.status()`", exc_info=e)
            return

    async def __call__(self):  # pragma: no cover
        """Contextualized async main loop. See :meth:`run`.

        This manages the top-level life cycle. See :class:`App`.
        """
        async with self.store:
            await asyncio.gather(*(cb() for cb in self._readies))
            async with self.cron, self.file, self.web:

                await self.hook.start.trigger(self)
                _logger.info("Running")
                try:
                    h = 0
                    while ...:
                        await asyncio.sleep(3600)
                        h += 1
                        _logger.info(f"Alive ~{h}h")
                        if 0 == h % self.settings.get("status_report_hours", 24):
                            await self._status()
                            await self.hook.status.trigger(self)

                except (KeyboardInterrupt, asyncio.CancelledError):
                    pass

                finally:
                    _logger.info("Stopping")
                    await self.hook.stop.trigger(self)

    def run(self, *, debug: bool | None = None):  # pragma: no cover
        """Sync wrapper to :meth:`__call__`."""
        try:
            asyncio.run(self(), debug=debug)
        except KeyboardInterrupt:
            pass
