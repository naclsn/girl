from __future__ import annotations

from logging import getLogger
from traceback import format_exception
from types import TracebackType
from typing import TYPE_CHECKING
from typing import override

from coolname import generate_slug

if TYPE_CHECKING:  # pragma: no cover
    from .app import App

from .proxy import ext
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

    __slots__ = ("app", "id", "runid", "is_new", "ext", "file", "web")

    def __init__(
        self,
        app: App,
        id: str,
        *,
        runid: str | None = None,
        ext_class: type[ext.ExtProxy] | None = None,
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
            ext_class = ext_class or ext.StoringExtProxy
            file_class = file_class or file.StoringFileProxy
            web_class = web_class or web.StoringWebProxy
        else:
            ext_class = ext_class or ext.LoadingExtProxy
            file_class = file_class or file.LoadingFileProxy
            web_class = web_class or web.LoadingWebProxy

        self.ext: ext.ExtProxy = ext_class(self)
        """Proxies arbitrary external accesses."""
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

    def tag(self, *tags: str):  # pragma: no cover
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
        await self.ext.close()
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
