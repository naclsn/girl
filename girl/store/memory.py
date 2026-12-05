from __future__ import annotations

from bisect import bisect_left
from bisect import bisect_right
from copy import deepcopy
from typing import override

from .base import BackendBase
from .base import RunInfoFull
from .base import RunInfoPartial


class BackendMemory(BackendBase):
    """Dumb store backend that just uses a dictionary.

    Of course, everything is lost at interpreter shutdown.
    """

    def __init__(self):
        self._runs_by_id_sorted_ts = dict[str, list[RunInfoFull]]()
        self._runs_by_runid = dict[str, RunInfoFull]()
        self._tags = set[str]()

    @override
    async def storerun(self, id: str, runid: str, run: RunInfoFull):
        ls = self._runs_by_id_sorted_ts.setdefault(id, [])
        at = len(ls)
        while at and run.ts < ls[at - 1].ts:
            at -= 1
        ls.insert(at, run)
        self._runs_by_runid[runid] = run
        self._tags.update(run.tags)

    @override
    async def loadrun(self, runid: str):
        return deepcopy(self._runs_by_runid[runid])

    @override
    async def listruns(
        self,
        id: str,
        *,
        min_ts: float,
        max_ts: float,
        any_tag: set[str],
    ):
        runs = self._runs_by_id_sorted_ts.get(id, [])
        before = bisect_left(runs, min_ts, key=lambda run: run.ts)
        after = bisect_right(runs, max_ts, key=lambda run: run.ts)
        return [
            RunInfoPartial(run.ts, run.runid, run.tags)
            for run in runs[before:after]
            if not any_tag or any_tag & run.tags
        ]

    @override
    async def knowntags(self):
        return self._tags.copy()

    @override
    async def status(self):
        return "(hellow)"

    @override
    async def __aenter__(self):
        return self

    @override
    async def __aexit__(self, *_):
        pass
