from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from collections.abc import Iterable
from datetime import date
from datetime import datetime
from logging import getLogger
from typing import TYPE_CHECKING
from typing import override

if TYPE_CHECKING:  # pragma: no cover
    from ..app import App

from .. import world
from .base import AlreadyObservedError
from .base import EventsBase

_logger = getLogger(__name__)

MONTHS = [
    ("january", "jan"),
    ("february", "feb"),
    ("march", "mar"),
    ("april", "apr"),
    ("may", "may"),
    ("june", "jun"),
    ("july", "jul"),
    ("august", "aug"),
    ("september", "sep", "sept"),
    ("october", "oct"),
    ("november", "nov"),
    ("december", "dec"),
]
DAYS = [
    ("monday", "mon"),  # datetime monday is 0
    ("tuesday", "tue", "tues"),
    ("wednesday", "wed"),
    ("thursday", "thu", "thur", "thurs"),
    ("friday", "fri"),
    ("saturday", "sat"),
    ("sunday", "sun"),
]


class _Schedule:
    __slots__ = "_minutes", "_hours", "_days", "_months", "_wdays", "_after", "_before"

    @staticmethod
    def _valid(it: int | Iterable[int], r: range, unit: str) -> list[int]:
        st = {it} if isinstance(it, int) else set(it)
        if not st:
            return []
        if any(isinstance(it, str) for it in st):  # special known case
            raise ValueError("cannot mix month days and weekdays")
        ls = sorted(st)
        if ls[0] not in r:
            raise ValueError(f"invalid {unit}: {ls[0]} not in {r}")
        if ls[-1] not in r:
            raise ValueError(f"invalid {unit}: {ls[-1]} not in {r}")
        return ls

    def __init__(
        self,
        minutes: int | Iterable[int],
        hours: int | Iterable[int],
        days: int | Iterable[int] | str | Iterable[str],
        months: int | str | Iterable[int | str],
        after: datetime | None = None,
        before: datetime | None = None,
    ):
        if after is not None and before is not None and before <= after:
            raise ValueError(f"'after' must precede 'before': {before!r} <= {after!r}")

        self._minutes = _Schedule._valid(minutes, range(0, 60), "minutes")
        self._hours = _Schedule._valid(hours, range(0, 24), "hours")

        days: ... = [days] if isinstance(days, (int, str)) else list(iter(days))
        self._days = self._wdays = None
        if not days:
            pass
        elif isinstance(days[0], int):
            self._days = _Schedule._valid(days, range(1, 32), "days")
        else:
            wdays = set[int]()
            for d in days:
                if not isinstance(d, str):
                    raise ValueError("cannot mix month days and weekdays")
                dd = d.strip().lower()
                d = next((d for d, nam in enumerate(DAYS) if dd in nam), None)
                if d is None:
                    raise ValueError(f"invalid day name {dd!r}")
                wdays.add(d)
            self._wdays = sorted(wdays)

        months = iter((months,) if isinstance(months, (int, str)) else months)
        self._months = list[int]()
        for m in months:
            if isinstance(m, str):
                mm = m.strip().lower()
                m = next((m + 1 for m, nam in enumerate(MONTHS) if mm in nam), None)
                if m is None:
                    raise ValueError(f"invalid month name {mm!r}")
            self._months.append(m)
        self._months = _Schedule._valid(self._months, range(1, 13), "months")

        self._after = after
        self._before = before

    @staticmethod
    def _present(ls: list[int] | None):
        if not ls:
            return "*"
        s = ""
        k = 0
        while k < len(ls):
            s += f",{ls[k]}"
            k += 1
            if k < len(ls) and ls[k] - 1 == ls[k - 1]:
                while k < len(ls) and ls[k] - 1 == ls[k - 1]:
                    k += 1
                s += f"-{ls[k - 1]}"
        return s[1:]

    @override
    def __str__(self):
        minutes = self._present(self._minutes)
        hours = self._present(self._hours)
        days = self._present(self._days)
        months = self._present(self._months)
        wdays = (
            " " + ",".join(DAYS[w][1].capitalize() for w in self._wdays)
            if self._wdays
            else ""
        )
        r = f"{minutes} {hours} {days} {months}{wdays}"
        if self._after:
            r = f"{self._after.strftime("%Y-%m-%dT%H:%M")} <= {r}"
        if self._before:
            r = f"{r} <= {self._before.strftime("%Y-%m-%dT%H:%M")}"
        return r

    def next_from(self, now: datetime) -> datetime | None:
        if self._after and now < self._after:
            return self.next_from(self._after)
        if self._before and self._before < now:
            return None

        for year in range(now.year, now.year + 4):
            for month in self._months or range(1, 13):
                # in the same year, we can skip month that are before
                if year == now.year and month < now.month:
                    continue

                for day in self._days or range(1, 32):
                    # in the same year and month, can skip days that are before
                    if year == now.year and month == now.month and day < now.day:
                        continue

                    try:
                        wday = date(year, month, day).weekday()
                        if self._wdays and wday not in self._wdays:
                            continue  # skip this weekday
                    except ValueError:
                        break  # invalid day for month (eg 31)

                    for hour in self._hours or range(0, 24):
                        for minute in self._minutes or range(0, 60):
                            candidate = datetime(year, month, day, hour, minute)
                            if candidate <= now:
                                continue
                            if self._before and self._before < candidate:
                                break
                            return candidate

    def __next__(self) -> datetime:  # pragma: no cover
        if r := self.next_from(datetime.now()):
            return r
        raise StopIteration


class EventsCron(EventsBase[Awaitable[None]]):
    """Event engine somewhat akin to crontab lines."""

    def __init__(self, app: App):
        self._app = app
        self._handlers = dict[str, tuple[_Schedule, __class__.Handler_, __class__.C_]]()

    @override
    def summary(self):
        txt = "Cron tab:\n"
        for sched, handler, _ in self._handlers.values():
            txt += f"    {sched} {handler}\n"
        return txt

    @override
    def event(
        self,
        minutes: int | Iterable[int],
        hours: int | Iterable[int],
        days: int | Iterable[int] | str | Iterable[str],
        months: int | str | Iterable[int | str],
        *,
        after: datetime | None = None,
        before: datetime | None = None,
    ):
        """Register a function to be called regularly.

        Limitation: because the crontab line is used as a friendly id,
        two handlers cannot have the same exact schedule.
        """
        sched = _Schedule(minutes, hours, days, months, after, before)

        id = str(sched)
        conf = (minutes, hours, days, months), {"after": after, "before": before}

        def adder[F: __class__.Handler_](fn: F) -> F:
            if id in self._handlers:
                raise AlreadyObservedError(__class__, id)

            self._handlers[id] = (sched, fn, conf)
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
        return (world,)

    @override
    def args_from_data(self, world: world.World):
        return (world,)

    async def _task_make(self, id: str, fn: EventsCron.Handler_):
        async with world.World(self._app, id) as w:
            _logger.debug(f"Cron event with {w!r}")
            await fn(w)

    def _task_done(self, task: asyncio.Task[None]):
        self._running.remove(task)
        if task.cancelled():
            return
        if e := task.exception():
            _logger.error("Task %s raised an exception:", task, exc_info=e)

    async def _loop(self):
        """The core task for this engine (implementation detail).

        It basically consists in a loop over the registered schedules
        to find the nearest one; it then waits this delay, runs it
        and repeat.
        """
        if not self._handlers:
            return
        self._running = set[asyncio.Task[None]]()

        try:
            _logger.info("Cron tab:")
            for sched, handler in self._handlers.items():
                _logger.info(f"    {sched} {handler}")

            # work off of a copy because scheds are remove as they are done,
            # but the event engine still needs to serve `.handlers`/`.handler`
            scheds = self._handlers
            while scheds:
                upcoming_dt = datetime.max
                upcoming_id = None
                allofthem = dict[str, datetime]()

                # iterate a copy so that it's safe to del[id]
                for id, (sched, _, _) in list(scheds.items()):
                    # if it was already in there, keep the old dt
                    # (if we had passed it, it still needs to run)
                    dt = allofthem.get(id, None) or next(sched, None)

                    if dt is None:
                        # removes schedules that are definitively done
                        del scheds[id]
                        continue

                    allofthem[id] = dt
                    if dt < upcoming_dt:
                        upcoming_dt, upcoming_id = dt, id
                # (nothing at all? check again.. this will probably
                # break the loop, when `scheds` is empty)
                if upcoming_id is None:
                    continue

                handler = scheds[upcoming_id][1]
                delay = (upcoming_dt - datetime.now()).total_seconds()
                if 0 < delay:
                    await asyncio.sleep(delay)
                allofthem.pop(upcoming_id)  # we'll be running this one now thanks

                task = asyncio.create_task(self._task_make(upcoming_id, handler))
                self._running.add(task)
                task.add_done_callback(self._task_done)

        except (KeyboardInterrupt, asyncio.CancelledError):
            pass

        finally:
            await asyncio.gather(*(t for t in self._running if t.cancel()))

    @override
    async def __aenter__(self):
        self._task = asyncio.create_task(self._loop())
        return self

    @override
    async def __aexit__(self, *_):
        self._task.cancel()
        await self._task
