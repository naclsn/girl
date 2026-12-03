from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from logging import getLogger
from typing import Generic
from typing import TypeVar
from typing import TypeVarTuple
from typing import overload

_logger = getLogger(__name__)

_R_ = TypeVar("_R_")
_P_ = TypeVarTuple("_P_")
_F_ = Callable[[*_P_], Awaitable[_R_]]


class Hook(Generic[*_P_, _R_]):
    """Hook system with dependency-based callback ordering."""

    __slots__ = ("_cbs", "_cbs_after", "_cbs_failed")
    # type Fn = Callable[[*_P_], Awaitable[_R_]] # TODO

    def __init__(self):
        self._cbs = set[_F_[*_P_, _R_]]()
        self._cbs_after = dict[_F_[*_P_, _R_], set[_F_[*_P_, _R_]]]()
        self._cbs_failed = dict[_F_[*_P_, _R_], set[_F_[*_P_, _R_]]]()

    @overload
    def __call__(self, cb: _F_[*_P_, _R_], /) -> _F_[*_P_, _R_]: ...
    @overload
    def __call__(
        self,
        /,
        *,
        before: set[_F_[*_P_, _R_]] | _F_[*_P_, _R_] | None = None,
        after: set[_F_[*_P_, _R_]] | _F_[*_P_, _R_] | None = None,
        failed: set[_F_[*_P_, _R_]] | _F_[*_P_, _R_] | None = None,
    ) -> Callable[[_F_[*_P_, _R_]], _F_[*_P_, _R_]]: ...

    def __call__(
        self,
        cb: _F_[*_P_, _R_] | None = None,
        /,
        *,
        before: set[_F_[*_P_, _R_]] | _F_[*_P_, _R_] | None = None,
        after: set[_F_[*_P_, _R_]] | _F_[*_P_, _R_] | None = None,
        failed: set[_F_[*_P_, _R_]] | _F_[*_P_, _R_] | None = None,
    ) -> _F_[*_P_, _R_] | Callable[[_F_[*_P_, _R_]], _F_[*_P_, _R_]]:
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

        def inner(cb: _F_[*_P_, _R_]):
            self._cbs.add(cb)
            self._cbs_after.setdefault(cb, set()).update(after)
            self._cbs_failed.setdefault(cb, set()).update(failed)
            for other in before:
                self._cbs_after.setdefault(other, set()).add(cb)
            return cb

        return inner(cb) if cb else inner

    def remove(self, cb: _F_[*_P_, _R_]):
        """Remove a callback.

        This works by python object identity (ie it must be
        the same object that was given to :meth:`__call__`).
        A :class:`KeyError` is raised otherwise.
        """
        self._cbs.remove(cb)
        del self._cbs_after[cb]
        del self._cbs_failed[cb]

    async def trigger(self, *ar: *_P_):
        """Trigger hook. Callbacks are invoked respectig constraints.

        Returns list of results/exception/none and the sets of fn that
        ran successfully, failed, didn't run at all.
        """
        todo = set[_F_[*_P_, _R_]]()
        done = set[_F_[*_P_, _R_]]()
        dood = set[_F_[*_P_, _R_]]()
        fart = set[_F_[*_P_, _R_]]()
        seq, go = asyncio.Condition(), False
        # set of these which won't cause a notify (ie condition not fulfilled)
        # when this set is exactly the same as todo then we deadlocked :D
        blocked = set[_F_[*_P_, _R_]]()

        async def sched(cb: _F_[*_P_, _R_]):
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
