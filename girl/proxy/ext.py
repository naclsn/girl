from __future__ import annotations

import json
import pickle
from abc import ABC
from abc import abstractmethod
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterable
from dataclasses import dataclass
from functools import wraps
from typing import TYPE_CHECKING
from typing import Concatenate
from typing import Literal
from typing import overload
from typing import override

if TYPE_CHECKING:  # pragma: no cover
    from ..world import World


@dataclass(frozen=True, slots=True)
class ExtConf[R]:
    ignore_params: set[int | str]
    ser: Callable[[R], bytes] | None
    de: Callable[[bytes], R] | None


def _short(o: object) -> str:
    if isinstance(o, (str, bytes)) and len(o) < 21 or isinstance(o, (int, float)):
        return repr(o)
    return hex(id(o))[2:]


class ExtProxy(ABC):
    """Proxies arbitrary external accesses (see :class:`World`).

    "External accesses" are user-provided arbitrary functions. The goal
    of this proxy is to wrap calls to these (see :meth:`generic`)::

        async def something(world: World, baba: str) -> dict[str, ...]:
            ...  # fetch something from somewhere

        thing = await world.web.generic(
            ExtConf(set(), json.dumps, json.loads),
            something,
            "you",
        )

    See @ :func:`ext_call` for a less cumbersome API.

    In the essence this means the following advantages:

    - on an actual run, the result is stored for later inspection;
    - on a replay, the result is loaded from the store;
    - on an entirely fake run, the whole call can be intercepted by
      a custom proxy (eg. mocking/testing, interactive debugging, ...)
    """

    @abstractmethod
    def __init__(self, world: World): ...  # pragma: no cover

    async def close(self): ...

    def key[R, **P](
        self,
        conf: ExtConf[R],
        f: Callable[Concatenate[World, P], Awaitable[R]],
        *a: P.args,
        **ka: P.kwargs,
    ) -> str:
        """The key used for storage.

        ``conf`` may specifies some argument that must be ignored.

        The representation for the key is not fixed anyways...
        If slim enough, it tries to be representative of its arguments.
        """
        a: ...
        ka: ...
        if conf.ignore_params:
            # the +1 is because World is a param that isn't in P but still in f
            a = tuple(v for k, v in enumerate(a) if k + 1 not in conf.ignore_params)
            ka = {k: v for k, v in ka.items() if k not in conf.ignore_params}
        sb = list[str]()
        if len(a) + len(ka) < 9:
            sb.extend(map(_short, a))
            sb.extend(f"{k}={_short(v)}" for k, v in ka.items())
        else:
            sb.append(_short(a))
            sb.append(_short(ka))
        r = f"{f.__name__}({', '.join(sb)})"
        return r if len(r) < 100 else r[:99] + "..."

    @abstractmethod
    async def generic[R, **P](
        self,
        conf: ExtConf[R],
        f: Callable[Concatenate[World, P], Awaitable[R]],
        *a: P.args,
        **ka: P.kwargs,
    ) -> R:
        """Generic external access.

        The actual behavior of this method is of course let to the
        implementing class, however the expectation is for the ``f``
        user function to be called with ``*a`` and ``**ka`` fed as
        arguments.

        ``conf`` specifies the serialization/deserialization functions.
        ``ser``/``de`` should both be ``None`` if and only if ``f`` is
        (expected) to be a ``None``-returning function. For
        ``ignore_params`` see :meth:`key`.

        See also :class:`ExtProxy` and :func:`ext_call`.
        """
        ...


class StoringExtProxy(ExtProxy):
    __slots__ = ("_world",)

    @override
    def __init__(self, world: World):
        self._world = world

    @override
    async def generic[R, **P](
        self,
        conf: ExtConf[R],
        f: Callable[Concatenate[World, P], Awaitable[R]],
        *a: P.args,
        **ka: P.kwargs,
    ) -> R:
        if conf.ser is None:
            return await f(self._world, *a, **ka)
        store_key = self.key(conf, f, *a, **ka)
        r = await f(self._world, *a, **ka)
        self._world.app.store.store(self._world, store_key, conf.ser(r))
        return r


class LoadingExtProxy(ExtProxy):
    __slots__ = ("_world",)

    @override
    def __init__(self, world: World):
        self._world = world

    @override
    async def generic[R, **P](
        self,
        conf: ExtConf[R],
        f: Callable[Concatenate[World, P], Awaitable[R]],
        *a: P.args,
        **ka: P.kwargs,
    ) -> R:
        if conf.de is None:
            # (in this case the return type R should be None)
            return  # pyright: ignore[reportReturnType]
        store_key = self.key(conf, f, *a, **ka)
        return conf.de(self._world.app.store.load(self._world, store_key))


type _Deco_[R, **P] = Callable[
    [Callable[Concatenate[World, P], Awaitable[R]]],
    Callable[Concatenate[World, P], Awaitable[R]],
]


@overload
def ext_call[**P](
    serde: Literal["none"], /, *, ignore_params: Iterable[int | str] = ()
) -> _Deco_[None, P]: ...


@overload
def ext_call[**P](
    serde: Literal["str"], /, *, ignore_params: Iterable[int | str] = ()
) -> _Deco_[str, P]: ...


@overload
def ext_call[R, **P](
    serde: Literal["json", "pickle"], /, *, ignore_params: Iterable[int | str] = ()
) -> _Deco_[R, P]: ...


@overload
def ext_call[R, **P](
    *,
    ignore_params: Iterable[int | str] = (),
    ser: Callable[[R], bytes],
    de: Callable[[bytes], R],
) -> _Deco_[R, P]: ...


def ext_call[R, **P](
    serde: str | None = None,
    /,
    *,
    ignore_params: Iterable[int | str] = (),
    ser: Callable[[R], bytes] | None = None,
    de: Callable[[bytes], R] | None = None,
) -> _Deco_[R, P]:
    """Thin decorator to make calls go through :attr:`World.ext`.

    A serialization/deserialization mean must be provided by either
    giving ``ser``+``de`` or with the shorthands ``serde``:

    - ``'none'``: the function returns ``None``, typ. a "write" op;
    - ``'str'``: the function returns `str`, use UTF-8 default encoding;
    - ``'json'``: the function's result needs to be json-serializable;
    - ``'pickle'``: use pickle.

    The order is important when combining it with
    :func:`girl.gbits.acache`::

        @ext_call('str')  # ignore_params={0} has no effect
        @acache(ignore_params={0})  # must ignore World
        async def query_user_name(world: World, id: str) -> str:
            return world.web.request_json('GET', "-://..")['name']

    This way calls to ``query_user_name`` will go through acache first
    (ie only the first ever call will actually perform the request) and
    the interaction go through the :attr:`World.ext` proxy regardless
    of hit or miss. Swapping the two will only use the proxy on misses.
    """
    ser: ...
    de: ...
    match serde:
        case "none":
            ser = de = None
        case "str":
            ser, de = str.encode, bytes.decode
        case "json":
            ser, de = json.dumps, json.loads
        case "pickle":
            ser, de = pickle.dumps, pickle.loads
        case _:
            assert ser and de
    conf = ExtConf(set(ignore_params), ser, de)

    def inner(f: Callable[Concatenate[World, P], Awaitable[R]], /):
        @wraps(f)
        async def w(world: World, *a: P.args, **ka: P.kwargs) -> R:
            return await world.ext.generic(conf, f, *a, **ka)

        setattr(w, "_conf", conf)
        return w

    return inner
