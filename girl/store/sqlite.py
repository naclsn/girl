from __future__ import annotations

import asyncio
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from sqlite3 import Connection
from typing import override

import aiosqlite

from .base import Base
from .base import RunInfoFull
from .base import RunInfoPartial


class BackendSqlite(Base):
    """Back data by a couple of SQLite tables.

    The ``path_or_conn`` constructor argument may be a file path-like
    object in which the database will live (note that ``":memory:"``
    is also valid, see :func:`sqlite3.connect` in the standard module).

    When it is a synchronous connection opened via the standard module
    directly, it must have been created with ``check_same_thread=False``
    as it will be used across threads. This is obviously not quite
    recommended.

    Runs are stored in 2 tables:

    - ``event_runs``, columns ``id``, ``runid``, ``ts`` and ``tags``
    - ``run_data``, columns ``runid``, ``key``, ``ts`` and ``data``

    ``tags`` of a run are stored as a sorted list of tab-separated items,
    with leading and trailing tab. This makes it possible to query by
    tag with the ``LIKE`` operator (for example)::

        SELECT runid FROM event_runs WHERE tags LIKE '%\\thi\\t%';

    Finally, the set of known tags is stored in its own table:

    - ``known_tags``, column ``tag``
    """

    def __init__(
        self,
        path_or_conn: str | Path | Connection | aiosqlite.Connection,
        /,
        *,
        # only keep so many entries
        roll_nb_entries: int | None = None,
        # remove (lazily) entries older than this
        roll_old_entries: timedelta | None = None,
        # vacuums when rolling and size is above this (in bytes);
        # only ever usefull in combination with one of the other `roll_`
        # it will also ever run an actual VACUUM if it can actually
        # reclaim enough to get below this size
        roll_vacuums_size: int | None = None,
    ):
        if isinstance(path_or_conn, Connection):
            self._path = None
            self._conn = aiosqlite.Connection(lambda: path_or_conn, 64)
        elif isinstance(path_or_conn, aiosqlite.Connection):
            self._path = None
            self._conn = path_or_conn
        else:
            self._path = Path(path_or_conn)

        # `storerun` (see method) has 3 aiosqlite calls;
        # aiosqlite enqueues operations and sends them to the sqlite thread,
        # however with each being separate `await` statement there could be
        # other operation mingled - tldr we need `storerun` to be atomic from
        # event loop point of view
        # can you do that with a simple dum `bool`? yes because asyncio cannot
        # interrupt nor reorder statements; but hey!
        self._store_grouping_lock = asyncio.Lock()

        self.roll_nb_entries = roll_nb_entries
        self.roll_old_entries = roll_old_entries
        self.roll_vacuums_size = roll_vacuums_size

    async def _roll_vacuum(self):
        """Roll table entries according to constructor arguments."""
        # we'll be deleting all entries before this ts (so by default none);
        # the roll_.. by below do a `max(delts, ..)` meaning that whichever
        # option makes it delete most prevail
        delts = 0.0
        also_vacuum = False

        if self.roll_nb_entries:
            # if asked to roll on nb of entries, find the one that would leave
            # this many after (sort by ts desc, offset skip nb, limit take 1)
            c = await self._conn.execute(
                rf"""
 SELECT ts FROM event_runs ORDER BY ts DESC
 LIMIT 1 OFFSET {self.roll_nb_entries}
 """,
                (),
            )
            # will not find any if there are less than nb entries total
            if ts := await c.fetchone():
                delts = max(delts, float(ts[0]))

        if self.roll_old_entries:
            delts = max(delts, (datetime.now() - self.roll_old_entries).timestamp())

        if self.roll_vacuums_size and delts:
            c = await self._conn.execute(
                r"""
     SELECT page_count * page_size as size, freelist_count
     FROM pragma_page_count(), pragma_freelist_count(), pragma_page_size()
     """,
                (),
            )
            if size_free := await c.fetchone():
                size, free = map(int, size_free)
                also_vacuum = (
                    self.roll_vacuums_size < size  # is too fat
                    and size - free < self.roll_vacuums_size  # can reclaim enough
                )

        if delts:
            await self._conn.executescript(
                rf"""
 BEGIN;
 DELETE FROM event_runs WHERE ts <= ?;
 DELETE FROM run_data WHERE ts <= ?;
 COMMIT;
 {'VACUUM;' if also_vacuum else ''}
 """,
                (delts, delts),
            )

    @staticmethod
    def _to_tagstr(tags: set[str]) -> str:
        """``<tab> <a-tag> <tab> <b-tag> <tab> ... <tab>``"""
        return f"\t" + "\t".join(sorted(tags)) + "\t"

    @staticmethod
    def _from_tagstr(tagstr: str) -> set[str]:
        """``<tab> <a-tag> <tab> <b-tag> <tab> ... <tab>``"""
        return set(tagstr[1:-1].split("\t")) if 2 < len(tagstr) else set()

    @override
    async def storerun(self, id: str, runid: str, run: RunInfoFull):
        # see comment at `__init__`
        async with self._store_grouping_lock:
            await self._conn.execute(
                r"INSERT INTO event_runs VALUES (?, ?, ?, ?)",
                (id, runid, run.ts, self._to_tagstr(run.tags)),
            )
            await self._conn.executemany(
                r"INSERT INTO run_data VALUES (?, ?, ?, ?)",
                [(runid, key, ts, data) for key, (ts, data) in run.data.items()],
            )
            await self._conn.executemany(
                r"INSERT INTO known_tags VALUES (?) ON CONFLICT DO NOTHING",
                [(tag,) for tag in run.tags],
            )
            await self._conn.commit()
            await self._roll_vacuum()

    @override
    async def loadrun(self, runid: str):
        c = await self._conn.execute(
            r"SELECT ts, tags FROM event_runs WHERE ? = runid",
            (runid,),
        )
        if (one := await c.fetchone()) is None:
            raise LookupError(f"no run for {runid!r}")
        ts, tagstr = one
        all = await self._conn.execute_fetchall(
            r"SELECT key, ts, data FROM run_data WHERE ? = runid ORDER BY ts",
            (runid,),
        )
        data = {key: (ts, data) for key, ts, data in all}
        return RunInfoFull(ts, runid, self._from_tagstr(tagstr), data)

    @override
    async def listruns(
        self,
        id: str,
        *,
        min_ts: float,
        max_ts: float,
        any_tag: set[str],
    ):
        # we insert user input in a 'LIKE' operand, so it's important to
        # escape '%' and '_'; i used '!' just because (\\\\ could be confusing)
        # using 'LIKE' means we get the unwanted ci, hence the pragma in aenter
        sortags = sorted(
            t.translate({ord("!"): "!!", ord("%"): "!%", ord("_"): "!_"})
            for t in any_tag
        )
        and_maybe_by_tag = (
            "AND ("
            + " OR ".join("tags LIKE '%\t'||?||'\t%' ESCAPE '!'" for _ in sortags)
            + ")"
            if any_tag
            else ""
        )
        all = await self._conn.execute_fetchall(
            rf"""
 SELECT ts, runid, tags FROM event_runs
 WHERE ? = id AND ts BETWEEN ? AND ? {and_maybe_by_tag}
 ORDER BY ts
 """,
            (id, min_ts, max_ts, *sortags),
        )
        return [
            RunInfoPartial(ts, runid, self._from_tagstr(tagstr))
            for ts, runid, tagstr in all
        ]

    @override
    async def knowntags(self):
        all = await self._conn.execute_fetchall("SELECT tag FROM known_tags")
        return set(str(t) for t, in all)

    @override
    async def status(self):
        c = await self._conn.execute(
            r"""
 SELECT (page_count - freelist_count) * page_size as size
 FROM pragma_page_count(), pragma_freelist_count(), pragma_page_size()
 """,
            (),
        )
        return f"{int((await c.fetchone() or (0,))[0]):_} B"

    @override
    async def __aenter__(self):
        self._conn = await (aiosqlite.connect(self._path) if self._path else self._conn)
        await self._conn.executescript(
            r"""
 PRAGMA case_sensitive_like = true; -- see `list_runs`

 BEGIN;

 CREATE TABLE IF NOT EXISTS event_runs (
    id    TEXT             NOT NULL, -- eg. "localhost:8080 GET /hi"
    runid TEXT PRIMARY KEY NOT NULL, -- eg. "some-banana"
    ts    REAL             NOT NULL,
    tags  TEXT             NOT NULL) -- eg. "\ttag1\ttag2\t" or empty "\t\t"
 STRICT, WITHOUT ROWID;

 CREATE TABLE IF NOT EXISTS run_data (
    runid TEXT             NOT NULL, -- eg. "some-banana"
    key   TEXT             NOT NULL, -- eg. "*request-body*" or "/some/file"
    ts    REAL             NOT NULL,
    data  BLOB             NOT NULL,
    FOREIGN KEY(runid) REFERENCES event_runs(runid),
    PRIMARY KEY(runid, key))
 STRICT, WITHOUT ROWID;

 CREATE TABLE IF NOT EXISTS known_tags (
    tag   TEXT PRIMARY KEY NOT NULL)
 STRICT, WITHOUT ROWID;

 COMMIT;
 """,
        )

    @override
    async def __aexit__(self, *_):
        # make sure pending worlds have been able to storerun properly
        async with self._store_grouping_lock:
            await self._conn.close()
