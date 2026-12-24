""""""

from base64 import b64decode
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterable
from functools import cached_property
from logging import getLogger
from pathlib import PurePath
from typing import Literal

from aiohttp import web

from ...app import App
from ...events.web import Request
from ...store.base import SearchTagSets
from ...world import World
from .. import procs
from ..procs import SearchTagSetsPlain

_logger = getLogger(__name__)

_STATIC_ROOT = PurePath(__file__).parent / "static"


# notif is external to the Webui class so it /can/ be used by itself (eg custom front)
async def notif(world: World, req: Request):
    res = web.WebSocketResponse()
    assert req._req, "not a real request? (crafted or replayed?)"
    await res.prepare(req._req)
    _logger.info("websocket listening for submissions")
    hook = world.app.hook.submit(
        lambda _app, id, runid, ts, tags: res.send_json(
            {"id": id, "runid": runid, "ts": ts, "tags": list(tags)}
        )
    )
    try:
        await res.receive()  # XXX: or asyncio.sleep loop? maybe listen for filters?
    except:
        await res.close()
        raise
    finally:
        world.app.hook.submit.remove(hook)
    return res


class Webui:
    """ """

    def __init__(
        self,
        app: App,
        bind: str | PurePath,
        subpath: str,
        /,
        *,
        tags: Iterable[str] = (),
        # if provided, basic auth will cover the following endpoints:
        #  - /-/api/data (if allowed)
        #  - /-/api/replay (if allowed)
        #  - /-/api/inject (if allowed)
        basic_auth_passwd: str | None = None,
        # by default, queries go [now-that .. now]; this includes:
        #  - the initial query at page load
        #  - force searches with no given min_ts
        query_default_backrange: float = 60 * 60 * 24,
        # these tags will be added by default to the search filters;
        # they can then be edited just like any other added manually
        initial_search_tags: SearchTagSets | SearchTagSetsPlain | None = None,
        # how many notifs will be at most put in the feed's list
        notif_limit: int = 500,
        # whether or not to use a web socket for live feed
        # (this does not close the /-/notif endpoint)
        notif_web_socket: bool = True,
        # rename page (browser tab) title
        app_name: str = "app",
        # not implemented
        favicon_path: str | PurePath | None = None,
        # allow obtaining all data from a run
        allow_data: bool = True,
        # possible to replay a run from webui; if it has an *exception*
        # then either replay from scratch or replay with same data
        allow_replay: bool = True,  # TODO
        # more powerfull than allow_replay, essentially remote code exec
        # (within the confins of existing event handlers)
        allow_inject: bool = True,  # TODO
    ):

        self._subpath = subpath
        self._tags = set(tags)
        self._basic_auth_passwd = basic_auth_passwd
        self._query_default_backrange = query_default_backrange
        if isinstance(initial_search_tags, SearchTagSets):
            self._initial_search_tags = initial_search_tags
        elif isinstance(initial_search_tags, dict):
            self._initial_search_tags = SearchTagSets(
                *(set(initial_search_tags[tt]) for tt in ("all", "any", "none"))
            )
        else:
            self._initial_search_tags = SearchTagSets(set(), set(), set())
        self._notif_limit = notif_limit
        self._notif_web_socket = notif_web_socket
        self._app_name = app_name
        self._favicon_path = favicon_path and str(favicon_path)
        self._allow_data = allow_data
        self._allow_replay = allow_replay
        self._allow_inject = allow_inject

        app.web.event(bind, "GET", f"{subpath}/{{file:(?:[^/]*)?}}")(self._serve)
        app.web.event(bind, "GET", f"{subpath}/-/notif")(self._notif)
        app.web.event(bind, "GET", f"{subpath}/-/sitelocal.json")(self._sitelocal)
        app.web.event(bind, "GET", f"{subpath}/-/api/handlers")(self._api_handlers)
        app.web.event(bind, "GET", f"{subpath}/-/api/events")(self._api_events)
        app.web.event(bind, "GET", f"{subpath}/-/api/data")(self._api_data)
        app.web.event(bind, "GET", f"{subpath}/-/api/tags")(self._api_tags)

    @cached_property
    def sitelocal(self):
        return {
            "subpath": self._subpath,
            "tags": list(self._tags),
            "basic_auth_passwd": self._basic_auth_passwd is not None,
            "query_default_backrange": self._query_default_backrange,
            "initial_search_tags": {
                "all": list(self._initial_search_tags.all),
                "any": list(self._initial_search_tags.any),
                "none": list(self._initial_search_tags.none),
            },
            "notif_limit": self._notif_limit,
            "notif_web_socket": self._notif_web_socket,
            "app_name": self._app_name,
            "favicon_path": self._favicon_path,
            "allow_data": self._allow_data,
            "allow_replay": self._allow_replay,
            "allow_inject": self._allow_inject,
        }

    @staticmethod
    def _auth(realm: Literal["data", "replay", "inject"]):
        def w(m: Callable[[Webui, World, Request], Awaitable[web.StreamResponse]]):
            async def w(self: Webui, world: World, req: Request):
                world.tag(*self._tags)

                if not getattr(self, f"_allow_{realm}", False):
                    world.tag("prohibited")
                    return req.respond(status=403)

                if self._basic_auth_passwd:
                    auth = req.header("Authorization")
                    if not auth or not "basic " == auth[:6].lower():
                        return req.respond(
                            headers={"WWW-Authenticate": f'Basic realm="{realm}"'},
                            status=401,
                        )
                    _, _, passwd = b64decode(auth[6:]).decode().partition(":")
                    if passwd != self._basic_auth_passwd:
                        world.tag("denied")
                        return req.respond(status=403)

                return await m(self, world, req)

            # functools.wraps breaks typing...
            for n in {"doc", "name", "qualname", "annotations", "annotate"}:
                setattr(w, f"__{n}__", getattr(m, f"__{n}__", None))
            return w

        return w

    async def _serve(self, world: World, req: Request):
        world.tag(*self._tags)
        file = req.match_info.get("file") or "index.html"
        _logger.info(f"get: {file}")
        if "favicon.ico" == file and self._favicon_path != None:
            file = self._favicon_path
            _logger.info(f"now: {file}")
        return req.respond(file=_STATIC_ROOT / file)

    async def _notif(self, world: World, req: Request):
        "wrapper for /notif to also have the tags"
        world.tag(*self._tags)
        return await notif(world, req)

    async def _sitelocal(self, world: World, req: Request):
        world.tag(*self._tags)
        return req.respond(json=self.sitelocal)

    async def _api_handlers(self, world: World, req: Request):
        world.tag(*self._tags)
        filter = req.rel_url.query.get("filter", "all:*")
        return req.respond(json=await procs.lshandlers(filter, app=world.app))

    async def _api_events(self, world: World, req: Request):
        world.tag(*self._tags)
        filter = req.rel_url.query.get("filter", "all:*")
        min_ts = req.rel_url.query.get("min_ts", "0")
        max_ts = req.rel_url.query.get("max_ts", "10e10")  # (consistent with lsevents)
        try:
            min_ts = float(min_ts)
        except:
            pass
        try:
            max_ts = float(max_ts)
        except:
            pass
        all = req.rel_url.query.getall("all", [])
        any = req.rel_url.query.getall("any", [])
        none = req.rel_url.query.getall("none", [])
        evs = await procs.lsevents(
            filter,
            min_ts,
            max_ts,
            {"all": all, "any": any, "none": none},
            app=world.app,
        )
        return req.respond(
            json={
                id: [
                    {"ts": run.ts, "runid": run.runid, "tags": sorted(run.tags)}
                    for run in runs
                ]
                for id, runs in evs.items()
            }
        )

    @_auth("data")
    async def _api_data(self, world: World, req: Request):
        runid = req.rel_url.query["runid"]
        run = await procs.lsdata(runid, app=world.app)
        return req.respond(
            json={
                "ts": run.ts,
                "runid": run.runid,
                "tags": sorted(run.tags),
                # 1. bytes cannot be json serialized: decode+backslash non utf8,
                # 2. python dict keep order but receiving end may not: use a list
                "data": [
                    {
                        "key": key,
                        "ts": ts,
                        # this will be transmitting secrets! there could be a way
                        # to hook in and filter data to blank out anything that should
                        "data": data.decode(errors="backslashreplace"),
                    }
                    for key, (ts, data) in run.data.items()
                ],
            }
        )

    async def _api_tags(self, world: World, req: Request):
        world.tag(*self._tags)
        return req.respond(json=sorted(await procs.lstags(app=world.app)))
