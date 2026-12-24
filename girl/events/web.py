from __future__ import annotations

import asyncio
import json as jsonn
from collections import defaultdict
from collections.abc import AsyncGenerator
from collections.abc import Awaitable
from functools import cached_property
from inspect import isasyncgenfunction
from inspect import iscoroutinefunction
from logging import getLogger
from pathlib import Path as StdPath
from pathlib import PurePath
from typing import TYPE_CHECKING
from typing import Callable
from typing import Literal
from typing import override

from aiohttp import web
from yarl import URL  # XXX: transitive dep

if TYPE_CHECKING:  # pragma: no cover
    from ..app import App

from .. import world
from .base import AlreadyObservedError
from .base import EventsBase

_logger = getLogger(__name__)

type MethodStr_ = Literal[
    "*",
    "CONNECT",
    "HEAD",
    "GET",
    "DELETE",
    "OPTIONS",
    "PATCH",
    "POST",
    "PUT",
    "TRACE",
]


class Request:
    """Shim class for :class:`aiohttp.web.Request`.

    There is no reason to construct one outside library code.

    Web event handlers will receive an instance of this class and
    are expected to return or yield a value with :meth:`respond`.
    """

    def __init__(
        self,
        world: world.World,
        method: MethodStr_,
        rel_url: URL,
        match_info: dict[str, str],
        head: dict[str, str],
        body: bytes,
        _req: web.Request | None,
    ):
        self._world = world
        self._req = _req
        self.method = method
        self.rel_url = rel_url
        self.match_info = match_info
        self._head = head
        self._body = body

    @cached_property
    def body(self):
        return self._body

    @cached_property
    def text(self):
        return self.body.decode()

    @cached_property
    def json(self):
        return jsonn.loads(self.text)

    def header(self, name: str, default: str | None = None, /):
        return self._head.get(name.lower(), default)

    _MISSING = object()

    def respond(
        self,
        *,
        body: bytes | None = None,
        text: str | None = None,
        json: object = _MISSING,
        file: str | PurePath | None = None,
        status: int = 200,
        reason: str | None = None,
        headers: dict[str, str] | None = None,
    ):
        """Respond to the request.

        This method must be called only once, and its result must be
        returned or yielded from the handler function.

        Exactly one of ``body``, ``text``, ``json`` or ``file`` must be
        provided.

        If using ``json``, the object needs to be compatible with
        :func:`json.dumps`, otherwise use ``text`` with manually
        serialized value.

        Using ``file`` will be more efficient than
        ``body=world.file(...).read`` but the later will be "tracked"
        properly (see :class:`girl.events.file.Path`)
        """
        if 1 < (
            (body is not None)
            + (text is not None)
            + (json is not Request._MISSING)
            + (file is not None)
        ):
            raise ValueError("need at most one of 'body', 'text', 'json' or 'file'")

        if file is not None:
            return web.FileResponse(file)

        content_type = None if text is None else "text/plain"
        if json is not Request._MISSING:
            content_type = "application/json"
            text = jsonn.dumps(json)
        if text is not None:
            body = text.encode()
        if "content-type" in map(str.lower, headers or ()):
            content_type = None

        return web.Response(
            body=body,
            status=status,
            reason=reason,
            headers=headers,
            content_type=content_type,
        )

    @classmethod
    async def _from_aiohttp(cls, world: world.World, req: web.Request):
        """Internal constructor for actual aiohttp requests.

        Called from aiohttp wrappers (see :meth:`EventsWeb.event`).

        Constructed with this method, the :class:`Request` object will
        have a :attr:`Request._req` attribute ("real request"). This
        may in particular be used alongside with
        :meth:`aiohttp.web.WebSocketResponse.prepare`.
        """
        headers = {k.lower(): v for k, v in req.headers.items()}
        body = await req.read()

        meth_url = f"{req.method} {req.rel_url}".encode("ascii")
        head = jsonn.dumps(headers).encode()
        match = jsonn.dumps(req.match_info).encode()
        world.app.store.store(world, "*request-url*", meth_url)
        world.app.store.store(world, "*request-match*", match)
        world.app.store.store(world, "*request-head*", head)
        world.app.store.store(world, "*request-body*", body)

        meth: ... = req.method  # cast str to literal
        return cls(world, meth, req.rel_url, req.match_info, headers, body, req)

    @classmethod
    def _from_storage(cls, world: world.World):
        """Internal constructor for a prior run (from storage).

        Called from :meth:`EventsWeb.args_from_store`.
        """
        meth_url = world.app.store.load(world, "*request-url*")
        match = world.app.store.load(world, "*request-match*")
        head = world.app.store.load(world, "*request-head*")
        body = world.app.store.load(world, "*request-body*")
        headers = jsonn.loads(head)
        match_info = jsonn.loads(match)
        meth, _, rel_url = meth_url.decode("ascii").partition(" ")

        meth: ... = meth  # cast str to literal
        return cls(world, meth, URL(rel_url), match_info, headers, body, None)


type _Ret_ = Awaitable[web.StreamResponse] | AsyncGenerator[web.StreamResponse]
type _Bind_ = tuple[str, int] | PurePath
type _WrapperAndFnAndConf_ = tuple[
    Callable[[web.Request], Awaitable[web.Response]],
    EventsWeb.Handler_,
    EventsWeb.C_,
]


class EventsWeb(EventsBase[_Ret_, Request]):
    """Event engine for an http server."""

    def __init__(self, app: App):
        self._app = app
        self._handlers = dict[str, _WrapperAndFnAndConf_]()

        self._apps = defaultdict[_Bind_, web.Application](web.Application)

    @override
    def summary(self):
        txt = ""
        for bind, app in self._apps.items():
            txt += f"{'TCP' if isinstance(bind, tuple) else 'Unix'} site on {bind}:\n"
            for r in app.router.routes():
                path = "(no resource)" if r.resource is None else r.resource.canonical
                fn = getattr(r.handler, "__wrapped__")
                txt += f"    {r.method} {path} {fn}\n"
        return txt

    @override
    def event(self, bind: str | PurePath, method: MethodStr_, path: str):
        """Register a function to be called with a request.

        If ``bind`` is a :class:`str` containing a ``":"``, it is parsed
        as a ``host:port`` pair and the server will listen on this network
        socket. Otherwise ``bind`` is interpreted as a file path for a
        Unix domain socket.

        ``method`` can be the special value ``"*"`` in which case the
        handler will receive requests for any http method.

        Because ``path`` is passed directly to
        :meth:`aiohttp.web.UrlDispatcher.add_route`, it accepts the
        same syntax (must start with a ``"/"``, can use ``"{name}"``..).

        The handler receiving the query must return or yield using
        :meth:`Request.respond`. If it yields, it will then resume its
        processing however will no longer be able to return or yield
        anything else.
        """
        if isinstance(bind, str) and ":" in bind:
            host, _, port = bind.partition(":")
            bindd = ("127.0.0.1" if "localhost" == host else host, int(port))
        else:
            bindd = PurePath(StdPath(bind).absolute())

        id = f"{bind} {method} {path}"
        conf: __class__.C_ = (bind, method, path), {}

        def adder[F: __class__.Handler_](fn: F) -> F:
            if id in self._handlers:
                raise AlreadyObservedError(__class__, id)

            if isasyncgenfunction(fn):

                async def wrapper(req: web.Request):
                    w = await world.World(self._app, id).__aenter__()
                    _logger.debug(f"Web event with {w!r} (generator - will resume)")
                    reqq = await Request._from_aiohttp(w, req)
                    _, fn, _ = self._handlers[id]
                    assert isasyncgenfunction(fn)
                    gen = fn(w, reqq)
                    try:
                        res: web.Response = await anext(gen)
                    except BaseException as e:
                        await w.__aexit__(type(e), e, e.__traceback__)
                        raise
                    # may resume in the background after early response,
                    # the session's world handle is kept live until then;
                    t = asyncio.create_task(__class__._resume_in_background(gen, w))
                    # `fut.result` will re-raise if there was an exception
                    t.add_done_callback(lambda fut: fut.result())
                    return res

            elif iscoroutinefunction(fn):

                async def wrapper(req: web.Request):
                    async with world.World(self._app, id) as w:
                        _logger.debug(f"Web event with {w!r}")
                        reqq = await Request._from_aiohttp(w, req)
                        _, fn, _ = self._handlers[id]
                        assert iscoroutinefunction(fn)
                        res: web.Response = await fn(w, reqq)
                        return res

            else:
                raise TypeError("handler should be async def with optionally a yield")

            setattr(wrapper, "__wrapped__", fn)
            self._apps[bindd].router.add_route(method, path, wrapper)
            self._handlers[id] = (wrapper, fn, conf)
            return fn

        return adder

    @override
    def handlers(self):
        return set(self._handlers)

    @override
    def handler(self, id: str):
        return self._handlers[id][1]

    @override
    def handler_conf(self, id: str):
        return self._handlers[id][2]

    @override
    def args_from_store(self, world: world.World):
        return world, Request._from_storage(world)

    def match_info(self, bind: str | PurePath, rel_url: str | URL):
        """Return the match info dict for the URL.

        ``bind`` is handled the same way as for :meth:`event`.

        Returns ``None`` when either:

        - the site indicated by ``bind`` does not exist;
        - the site does not have any match for the URL path.
        """
        if isinstance(bind, str) and ":" in bind:
            host, _, port = bind.partition(":")
            bindd = ("127.0.0.1" if "localhost" == host else host, int(port))
        else:
            bindd = PurePath(StdPath(bind).absolute())

        app = self._apps.get(bindd)
        if app is None:
            return None
        url_part = rel_url.path_safe if isinstance(rel_url, URL) else rel_url

        # most of this logic was extracted from UrlDispatcher
        # (3.14.5 i believe) except we don't need more than this
        # it is ofc significantly worse in many ways
        while url_part:
            for res in app.router.resources():
                assert isinstance(res, web.Resource)
                match_info = res._match(url_part)
                if match_info is not None:
                    return match_info
            if url_part == "/":
                break
            url_part = url_part.rpartition("/")[0] or "/"

    @override
    def args_from_data(
        self,
        world: world.World,
        method: MethodStr_,
        bind: str | PurePath,
        rel_url: str | URL,
        /,
        *,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ):
        assert world.app.web is self  # sanity
        match_info = self.match_info(bind, rel_url)
        return world, Request(
            world, method, URL(rel_url), match_info or {}, headers or {}, body, None
        )

    @staticmethod
    async def _resume_in_background(gen: AsyncGenerator[object], world: world.World):
        _logger.debug(f"{world!r} resuming in the background")
        try:
            await anext(gen, None)
        except BaseException as e:
            await world.__aexit__(type(e), e, e.__traceback__)
            raise
        await world.__aexit__()

    @override
    async def __aenter__(self):
        async def _serv(bind: _Bind_, app: web.Application):
            # default timeout is 60s, however it's not rare to have eg
            # an active ws connection at shutdown in which case it makes
            # no sense waiting that long; pack up and leave asap
            runn = web.AppRunner(app, shutdown_timeout=0.1)
            await runn.setup()

            if isinstance(bind, tuple):
                site_log = f"TCP site on {bind}:"
                await web.TCPSite(runn, *bind).start()
            else:
                site_log = f"Unix site on {bind}:"
                await web.UnixSite(runn, str(bind)).start()

            _logger.info(site_log)
            for r in app.router.routes():
                path = "(no resource)" if r.resource is None else r.resource.canonical
                fn = getattr(r.handler, "__wrapped__")
                _logger.info(f"    {r.method} {path} {fn}")

            return runn

        self._runners = await asyncio.gather(*(_serv(*p) for p in self._apps.items()))
        return self

    @override
    async def __aexit__(self, *_):
        await asyncio.gather(*(runn.cleanup() for runn in self._runners))

    @staticmethod
    async def fake_event_helper(
        fn: EventsWeb.Handler_, world: world.World, req: Request
    ):  # pragma: no cover
        """Help with ``HttpHandler`` being either coro or asyncgen.

        Usage::

            async with World(app, id) as world:
                await app.web.fake_event_helper(
                    fn, *app.web.args_from_data(world, *...)
                )
        """
        if isasyncgenfunction(fn):
            gen = fn(world, req)
            res: web.Response = await anext(gen)
            await anext(gen, None)
            return res

        elif iscoroutinefunction(fn):
            return await fn(world, req)

        assert not "reachable"
