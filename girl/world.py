from __future__ import annotations

from asyncio import Future
from asyncio import get_event_loop  # for create_future
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Container
from functools import wraps
from logging import getLogger
from traceback import format_exception
from types import TracebackType
from typing import TYPE_CHECKING
from typing import ParamSpec
from typing import TypeVar
from typing import overload
from typing import override

from coolname import generate_slug

if TYPE_CHECKING:  # pragma: no cover
    from .app import App

from .proxy import file
from .proxy import web

_logger = getLogger(__name__)


class World:
    """Proxy to any external interaction.

    The idea behind this proxy object is to have every run associated
    with one. Any interaction the run makes with the outside world (say
    reading a file or making a web request) is intercepted and performed
    by this proxy. Transiting bytes can then be tracked and saved and
    the whole run can be inspected or even replayed exactly as it was
    at the time (regardless of external system changes).

    It also acts as a context manager which:

    - prepares/signals the store backend for a new or not new run
    - intercepts ``*exception*`` if appropriate (it is still raised)

    An instance of :class:`World` is automatically constructed and
    handed to handlers for actual events. However, it may also be
    constructed manually when needed::

        # eg. @app.web.event('localhost:8080', 'GET', '/hi/{name}')
        id = 'localhost:8080 GET /hi/{name}'
        fn = app.web.handler(id)

        # replay a run
        async with World(app, id, runid='some-prior-run') as world:
            await fn(*app.web.args_from_store(world))

        # fake an event
        async with World(app, id) as world:
            await fn(*app.web.args_from_data(world, *...))

    The proxy classes default to the storing variants unless
    ``runid`` is provided in which case they default to the
    loading ones.
    """

    __slots__ = ("app", "id", "runid", "is_new", "web", "file")

    def __init__(
        self,
        app: App,
        id: str,
        *,
        runid: str | None = None,
        file_class: type[file.FileProxy] | None = None,
        web_class: type[web.WebProxy] | None = None,
    ):
        self.app = app

        self.id = id
        self.runid = runid or generate_slug(app.settings.get("slug_pattern"))

        self.is_new = runid is None
        """if `runid` is not given, then it is a 'new run'
        (will store, won't load)"""
        if self.is_new:
            file_class = file_class or file.StoringFileProxy
            web_class = web_class or web.StoringWebProxy
        else:
            file_class = file_class or file.LoadingFileProxy
            web_class = web_class or web.LoadingWebProxy

        self.file: file.FileProxy = file_class(self)
        """Proxies file system related accesses."""
        self.web: web.WebProxy = web_class(self)
        """Proxies web HTTP related accesses."""

    async def __aenter__(self):
        """Prepare run.

        See also :meth:`girl.store.base.Store.beginrun`.
        """
        _logger.info(f"enter {self!r}")
        await self.app.store.beginrun(self)
        return self

    def tag(self, *tags: str):
        """Add tags to the run.

        Tags must be of at most 40 characters (per default setting) and
        must not contain ASCII control codes (only space and above).
        This in particular includes characters like ``\\t \\n \\r``...
        Invalid tags are simply ignored.

        Tags are of course only added if the run is "real" (eg. not
        replaying a prior run).
        """
        if not self.is_new:
            return
        max = self.app.settings.get("tag_max_len", 40)
        for tag in tags:
            # 32 is ord(' '); all char before that are illegal -- see ascii(7)
            if len(tag) < max and all(32 <= ord(c) for c in tag):
                self.app.store.tagrun(self, tag)
            else:
                _logger.warning(f"ignored illegal tag: {tag!r} in {self!r}")

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ):
        """Finalize run.

        See also :meth:`girl.store.base.Store.finishrun`.

        If the run was interrupted by an exception, the trace is stored
        as part of the run under the key ``*exception*``.
        """
        await self.file.close()
        await self.web.close()

        if exc_value is not None and self.is_new:
            trace = "".join(format_exception(exc_value)).encode()
            self.app.store.store(self, "*exception*", trace)
            self.tag("exception", type(exc_value).__name__)

        await self.app.store.finishrun(self)
        _logger.info(f"exit {self!r}")

    @override
    def __repr__(self):
        return f"<world.World {self.id!r} {self.runid!r}>"


_P_ = ParamSpec("_P_")
_R_ = TypeVar("_R_")


@overload
def acache(
    user_function: Callable[_P_, Awaitable[_R_]], /
) -> Callable[_P_, Awaitable[_R_]]: ...


@overload
def acache(
    *,
    maxsize: int | None = None,
    ignore_params: Container[int | str] = (),
) -> Callable[[Callable[_P_, Awaitable[_R_]]], Callable[_P_, Awaitable[_R_]]]: ...


def acache(
    user_function: Callable[_P_, Awaitable[_R_]] | None = None,
    /,
    *,
    maxsize: int | None = None,
    ignore_params: Container[int | str] = (),
) -> ...:
    """Async cache around an assumed pure function.

    Async safe, not thread safe (for a given wrapped function).

    Exceptions are also cached.

    Arguments to the cached function must be hashable, otherwise
    the result is simply not cached. Parameters may be ignored from
    the cache key with ``ignore_params``:

    - a :class:`int` item means ignore the 0-base positional argument,
    - a :class:`str` item means ignore the matching keyworld argument.

    View the cache statistics tuple (hits, misses, maxsize, currsize)
    with ``f.cache_info()``. Clear the cache and statistics with
    ``f.cache_clear()``. Access the underlying function with
    ``f.__wrapped__``.

        "Async pure? A pure function should always be sync!"
        What about an external API call?
    """

    def impl(user_function: Callable[_P_, Awaitable[_R_]], /):
        hits = misses = 0
        cache = dict[tuple[object, ...], Future[_R_]]()

        @wraps(user_function)
        async def w(*a: _P_.args, **ka: _P_.kwargs):
            nonlocal hits, misses

            ar = tuple(v for k, v in enumerate(a) if k not in ignore_params) + tuple(
                (k, v) for k, v in ka.items() if k not in ignore_params
            )
            try:
                # when the cache is empty .pop doesn't hash its argument
                # and raises KeyError right away; invoke the hashing explicitly
                hash(ar)
                # explicitly removing and re-adding it makes it go
                # to the end (dicts are in insertion order)
                cache[ar] = r = cache.pop(ar)
                hits += 1

            except TypeError:
                misses += 1  # considered a cache miss...
                _logger.warning(f"not caching: unhashable args to {user_function!r}")
                return await user_function(*a, **ka)

            except KeyError:
                misses += 1
                cache[ar] = r = get_event_loop().create_future()
                try:
                    r.set_result(await user_function(*a, **ka))
                except BaseException as exc:
                    r.set_exception(exc)

                if maxsize is not None and maxsize < len(cache):
                    # delete the first entry (oldest in insertion order) which
                    # isn't currently being computed; worse case scenario it's
                    # ours and this cache is poorly configured
                    del cache[next(k for k, v in cache.items() if v.done())]

            return await r

        def clear():
            nonlocal hits, misses
            hits = misses = 0
            cache.clear()

        setattr(w, "cache_info", lambda: (hits, misses, maxsize, len(cache)))
        setattr(w, "cache_clear", clear)
        return w

    return impl if user_function is None else impl(user_function)
