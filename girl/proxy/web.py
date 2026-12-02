from __future__ import annotations

import json
from abc import ABC
from abc import abstractmethod
from collections.abc import Awaitable
from typing import TYPE_CHECKING
from typing import Callable
from typing import Concatenate
from typing import ParamSpec
from typing import TypeVar
from typing import override

# not using direct 'from' import for mocking to work
import aiohttp

if TYPE_CHECKING:  # pragma: no cover
    from ..world import World

_Params_ = ParamSpec("_Params_")
_RetInner_ = TypeVar("_RetInner_")
_RetProxy_ = TypeVar("_RetProxy_")
_SelfInner_ = TypeVar("_SelfInner_")
_SelfProxy_ = TypeVar("_SelfProxy_")


def _proxies(
    _proxied: Callable[Concatenate[_SelfInner_, _Params_], _RetInner_],
) -> Callable[
    [Callable[Concatenate[_SelfProxy_, _Params_], _RetProxy_]],
    Callable[Concatenate[_SelfProxy_, _Params_], _RetProxy_],
]:
    """Used internally to carry a method's signature from one class to
    a corresponding method on a proxy class."""
    return lambda proxy: proxy


class WebProxy(ABC):
    """Proxies web HTTP related accesses (see :class:`World`).

    The underlying :class:`aiohttp.ClientSession` can be configured
    through :attr:`app.App.settings`. For example, this may be
    reasonable::

        app = App(
            ...,
            {
                ...,
                "world_web": {"raise_for_status": True},
            },
        )

    A single session is constructed lazily so as to not add overhead
    to runs not needing web access.
    """

    @abstractmethod
    def __init__(self, world: World): ...  # pragma: no cover

    async def close(self): ...

    @_proxies(aiohttp.ClientSession.request)
    async def request(self, method: ..., url: ..., **kwargs: ...):
        """Makes a simple untracked request and discard the result.

        This can be preferable for PUT/PATCH/.. when there is no need
        to store the result for later inspection/replay.

        This in particular means that an inspection/replay will likely
        not have a correct return value.
        """
        await self.request_bytes(method, url, **kwargs)

    @abstractmethod
    @_proxies(aiohttp.ClientSession.request)
    async def request_bytes(self, method: ..., url: ..., **kwargs: ...) -> bytes:
        """Send an HTTP request, receive the result as bytes."""

    @_proxies(aiohttp.ClientSession.request)
    async def request_text(self, method: ..., url: ..., **kwargs: ...):
        """Send an HTTP request, decode the result as text."""
        return (await self.request_bytes(method, url, **kwargs)).decode()

    @_proxies(aiohttp.ClientSession.request)
    async def request_json(self, method: ..., url: ..., **kwargs: ...):
        """Send an HTTP request, load the result as JSON."""
        return json.loads(await self.request_text(method, url, **kwargs))


class StoringWebProxy(WebProxy):
    __slots__ = ("_world", "_inner")

    def __init__(self, world: World):
        self._world = world
        self._inner = None

    @override
    async def close(self):
        if self._inner is not None:
            await self._inner.close()

    @property
    def _sess(self):
        """Directly retrieve the :class:`aiohttp.ClientSession`.

        This should normally not be necessary outside library code.
        """
        if self._inner is None:
            se = self._world.app.settings.get("world_web") or {}
            self._inner = aiohttp.ClientSession(**se)
        return self._inner

    @override
    async def request(self, method: ..., url: ..., **kwargs: ...):
        async with self._sess.request(method, url, **kwargs):
            ...

    @override
    async def request_bytes(self, method: ..., url: ..., **kwargs: ...) -> bytes:
        raise_for_status: bool | Callable[[aiohttp.ClientResponse], Awaitable[None]] = (
            kwargs.pop("raise_for_status", self._sess.raise_for_status)
        )

        async with self._sess.request(
            method,
            url,
            **kwargs,
            raise_for_status=False,  # don't raise yet, lemme save data first
        ) as r:
            data = await r.read()
        self._world.app.store.store(self._world, f"{method} {url}", data)

        if callable(raise_for_status):
            await raise_for_status(r)
        elif raise_for_status:
            r.raise_for_status()

        return data


class LoadingWebProxy(WebProxy):
    __slots__ = ("_world",)

    def __init__(self, world: World):
        self._world = world

    @override
    async def request(self, method: ..., url: ..., **kwargs: ...):
        pass

    @override
    async def request_bytes(self, method: ..., url: ..., **kwargs: ...) -> bytes:
        return self._world.app.store.load(self._world, f"{method} {url}")
