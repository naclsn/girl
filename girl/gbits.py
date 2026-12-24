"""Random generic bits and bobs."""

from __future__ import annotations

import asyncio
from asyncio import Future
from asyncio import get_event_loop  # for create_future
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterable
from functools import wraps
from logging import getLogger
from typing import overload

_logger = getLogger(__name__)


class Hook[R, *P]:
    """Hook system with dependency-based callback ordering."""

    __slots__ = ("_cbs", "_cbs_after", "_cbs_failed")
    type Fn_ = Callable[[*P], Awaitable[R]]

    def __init__(self):
        self._cbs = set[Hook[R, *P].Fn_]()
        self._cbs_after = dict[Hook[R, *P].Fn_, set[Hook[R, *P].Fn_]]()
        self._cbs_failed = dict[Hook[R, *P].Fn_, set[Hook[R, *P].Fn_]]()

    @overload
    def __call__(self, cb: Fn_, /) -> Fn_: ...
    @overload
    def __call__(
        self,
        /,
        *,
        before: set[Fn_] | Fn_ | None = None,
        after: set[Fn_] | Fn_ | None = None,
        failed: set[Fn_] | Fn_ | None = None,
    ) -> Callable[[Fn_], Fn_]: ...

    def __call__(
        self,
        cb: Fn_ | None = None,
        /,
        *,
        before: set[Fn_] | Fn_ | None = None,
        after: set[Fn_] | Fn_ | None = None,
        failed: set[Fn_] | Fn_ | None = None,
    ) -> Fn_ | Callable[[Fn_], Fn_]:
        """Register a callback for this hook.

        This is meant to be used as a decorator::

            when = Hook()

            @when
            async def hi(): ...
            @when(before=hi)
            async def oh(): ...

        The meaning of the config params are:

        - ``before``: the new callback must run before this set;
        - ``after``: the new callback must run after this set;
        - ``failed``: run when this set failed.

        ``before`` is exactly equivalent to having ``after`` at the
        registering of each other callback in the set. ``failed`` means
        the whole set must have failed for it to run. If both ``after``
        and ``failed`` are provided, it is an "or" condition.

        If using a custom class with a ``__call__`` magic method, the
        class instance must also be hashable.
        """
        before = {before} if callable(before) else before or set()
        after = {after} if callable(after) else after or set()
        failed = {failed} if callable(failed) else failed or set()

        def inner(cb: Hook[R, *P].Fn_):
            self._cbs.add(cb)
            self._cbs_after.setdefault(cb, set()).update(after)
            self._cbs_failed.setdefault(cb, set()).update(failed)
            for other in before:
                self._cbs_after.setdefault(other, set()).add(cb)
            return cb

        return inner(cb) if cb else inner

    def remove(self, cb: Fn_):
        """Remove a callback.

        This works by python object identity (ie it must be
        the same object that was given to :meth:`__call__`).
        A :class:`KeyError` is raised otherwise.
        """
        self._cbs.remove(cb)
        del self._cbs_after[cb]
        del self._cbs_failed[cb]

    async def trigger(self, *ar: *P):
        """Trigger hook. Callbacks are invoked respecting constraints.

        Returns list of results/exception/none and the sets of fn that
        ran successfully, failed, didn't run at all.
        """
        todo = set[Hook[R, *P].Fn_]()
        done = set[Hook[R, *P].Fn_]()
        dood = set[Hook[R, *P].Fn_]()
        fart = set[Hook[R, *P].Fn_]()
        seq, go = asyncio.Condition(), False
        # set of these which won't cause a notify (ie condition not fulfilled)
        # when this set is exactly the same as todo then we deadlocked :D
        blocked = set[Hook[R, *P].Fn_]()

        async def sched(cb: Hook[R, *P].Fn_):
            after, failed = self._cbs_after[cb], self._cbs_failed[cb]
            destiny = False

            def motivation():
                nonlocal destiny
                if not go:
                    return

                destiny = bool(
                    (not after and not failed)  # waiting on nothing
                    or (after and after <= done)  # all our afters are in done
                    or (failed and failed <= dood)  # same deal for failed
                )
                giveup = bool(
                    (after - todo or failed - todo)  # some dependencies not in todo
                    or blocked == todo  # heat death type shi
                )

                if destiny or giveup:
                    if not destiny:
                        fart.add(cb)
                        if cb in blocked:
                            blocked.remove(cb)
                    return True

                blocked.add(cb)
                seq.notify_all()

            async with seq:
                todo.add(cb)
                seq.notify_all()
                await seq.wait_for(motivation)

            r = None
            # if here because the actual condition checks, go ahead
            # otherwise give up on your dreams (frfr)
            if destiny:
                try:
                    r = await cb(*ar)
                    done.add(cb)
                except BaseException:
                    dood.add(cb)

            async with seq:
                todo.remove(cb)
                # if we don't give up, maybe we leave a mark on the world
                # for other to get inspired by and move past there blockage
                if cb not in fart:
                    blocked.clear()
                seq.notify_all()
            return r

        async def spark():
            async with seq:
                await seq.wait_for(lambda: self._cbs == todo)
                nonlocal go
                go = True
                seq.notify_all()

        o = list(self._cbs)  # pin the ordering
        _, *res = await asyncio.gather(spark(), *map(sched, o), return_exceptions=True)
        return dict(zip(o, res)), done, dood, fart


@overload
def acache[R, **P](
    user_function: Callable[P, Awaitable[R]], /
) -> Callable[P, Awaitable[R]]: ...


@overload
def acache[R, **P](
    *,
    maxsize: int | None = None,
    ignore_params: Iterable[int | str] = (),
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]: ...


def acache[R, **P](
    user_function: Callable[P, Awaitable[R]] | None = None,
    /,
    *,
    maxsize: int | None = None,
    ignore_params: Iterable[int | str] = (),
) -> ...:
    """Cache around an assumed pure async function.

    Async safe, not thread safe (for a given wrapped function).

    Exceptions are also cached and re-raised.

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
        That'll happen...
    """

    def impl(user_function: Callable[P, Awaitable[R]], /):
        hits = misses = 0
        cache = dict[tuple[object, ...], Future[R]]()

        @wraps(user_function)
        async def w(*a: P.args, **ka: P.kwargs):
            nonlocal hits, misses

            ar = (
                tuple(v for k, v in enumerate(a) if k not in ignore_params)
                + tuple((k, v) for k, v in ka.items() if k not in ignore_params)
                if ignore_params
                else a + tuple(ka.items())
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
