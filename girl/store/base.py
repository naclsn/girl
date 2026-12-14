from __future__ import annotations

from abc import ABC
from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from logging import getLogger
from time import time
from types import TracebackType
from typing import TYPE_CHECKING
from typing import Self

if TYPE_CHECKING:  # pragma: no cover
    from ..world import World

_logger = getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RunInfoPartial:
    """Lightweight dataclass representing meta information on a run."""

    ts: float
    runid: str
    tags: set[str]


@dataclass(frozen=True, slots=True)
class RunInfoFull(RunInfoPartial):
    """Heavyweight dataclass extending :class:`RunInfoPartial`."""

    data: dict[str, tuple[float, bytes]]


@dataclass(frozen=True, slots=True)
class SearchTagSets:
    """Sets of tags describing a complex search."""

    all: set[str]
    any: set[str]
    none: set[str]


class BackendBase(ABC):
    """The trait a class must implement to be eligible as a backend.

    A backend stores data related to a run. The schema is described
    by the :class:`RunInfoFull` class. :attr:`RunInfoPartial.runid`
    is unique by itself; that is even though ``id`` is given when
    storing, it must not be needed for retrieval.

    See the related class :class:`Store`.

    This is described as an abstract base class so as to have proper
    type tagging and for future proofing.

    Backends should be asynchronous and not block the main thread.

    The backend may implement its own in-storage compression;
    also consider using the ``compress`` and ``decompress``
    arguments to :class:`Store`.
    """

    @abstractmethod
    async def storerun(self, id: str, runid: str, run: RunInfoFull):
        """Store the data associated with a run.

        The run does not exists in the store so far (or it is a bug).
        Runs, as stored, are considered immutable. ``runid`` must be
        sufficient to retrieve the full run.

        This methode is expected to actively and asynchronously store
        and flush data to the backend.
        """

    @abstractmethod
    async def loadrun(self, runid: str) -> RunInfoFull:
        """Load the data associated with a run.

        This must return all the data associated with a run, which
        may be a heavy operation.
        """

    @abstractmethod
    async def listruns(
        self,
        id: str,
        /,
        *,
        min_ts: float,
        max_ts: float,
        tags: SearchTagSets,
    ) -> list[RunInfoPartial]:
        """List stored runs with a shallow structures.

        The filtering arguments are always given.
        Runs should be filtered to verify::

            min_ts <= run.ts <= max_ts
            and tags.all <= run.tags
            and (not tags.any or tags.any & run.tags)
            and not (tags.none & run.tags)

        ``min_ts < max_ts`` is always verified. ``min_ts`` can be 0 and
        ``max_ts`` can go up to 10e10 as meaning "infinity".
        ``any_tag`` may be empty, in which case all runs are selected.
        Values in ``any_tag`` may not have been sanitized.
        """

    @abstractmethod
    async def knowntags(self) -> set[str]:
        """List known tags.

        This is expected to be a rather cheap operation:
        the backend should arrange to cache this set.
        """

    @abstractmethod
    async def status(self) -> str:
        """Free-form status report."""

    @abstractmethod
    async def __aenter__(self) -> Self:
        """Called to start the backend.

        Any creation of directories, file, table, .. may be performed.
        """

    @abstractmethod
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ):
        """Called to stop the backend.

        The backend may first finish ongoing transactions.
        """


@dataclass(slots=True)
class _Rc_Info:
    info: RunInfoFull
    rc: int = 0


class Store:
    """Stores data and information for transiting events.

    The :class:`Store` class shells around a backend. External
    backends can be created by implementing :class:`BackendBase`;
    shipped:
    - :class:`BackendMemory`
    - :class:`BackendSqlite`

    The ``compress`` and ``decompress`` arguments are used at backend
    boundary. These must be :class:`bytes` to :class:`bytes` and will
    be invoked with the whole chunk to compress/decompress. You most
    certainly want it so that::

        decompress(compress(<bytes>)) = <bytes>

    However you should think about it twice whether compression actually
    brings more than it hinders.
    """

    def __init__(
        self,
        backend: BackendBase,
        /,
        *,
        compress: Callable[[bytes], bytes] | None = None,
        decompress: Callable[[bytes], bytes] | None = None,
    ):
        self._backend = backend
        self._ongoing = dict[tuple[str, str], _Rc_Info]()
        self.compress = compress
        self.decompress = decompress

    async def _storerun(self, id: str, runid: str, run: RunInfoFull):
        """Internal boundary with the backend."""
        if cf := self.compress:
            for key, (ts, data) in run.data.items():
                run.data[key] = ts, cf(data)
        await self._backend.storerun(id, runid, run)

    async def _loadrun(self, runid: str) -> RunInfoFull:
        """Internal boundary with the backend."""
        run = await self._backend.loadrun(runid)
        if df := self.decompress:
            for key, (ts, data) in run.data.items():
                run.data[key] = ts, df(data)
        return run

    def store(self, world: World, key: str, data: bytes):
        """Store ``data`` under ``key`` for the run.

        Note that ``data`` is not stored directly but buffered until
        the run ends (or raises).

        The :class:`World` object would have been created without
        a ``runid`` argument at all.

        This is the public interface, still it is very rarely used
        directly but rather through "proxies" (see :class:`World`).

        If a run stores multiple times under the same key, only the
        first one is stored as is. Following stores will have the
        key suffixed with the timestamp.
        """
        assert world.is_new, "weird state: store would override data"

        ts = time()
        entries = self._ongoing[world.id, world.runid].info.data
        if key in entries:
            key = f"{key} ({ts})"
            assert key not in entries
        entries[key] = ts, data

    def load(self, world: World, key: str) -> bytes:
        """Load the data stored under ``key`` for this run.

        Note that all the data for the run are already loaded and
        buffered in the store.

        The :class:`World` object would have been created with
        a ``runid`` argument matching an existing run.

        This is the public interface, still it is very rarely used
        directly but rather through "proxies" (see :class:`World`).

        If the run stored multiple times under the same key, this does
        not attempt to reclaim the correct entry. The result from the
        first call is re-used each time.

        :raises KeyError: entry not found.
        """
        assert not world.is_new, "weird state: load wouldn't find data"

        entries = self._ongoing[world.id, world.runid].info.data
        _, data = entries[key]
        return data

    def tagrun(self, world: World, tag: str):
        """Add a tag to the run.

        The :class:`World` object would have been created without
        a ``runid`` argument at all.

        This is the public interface, still it is very rarely used
        directly but rather through "proxies" (see :meth:`World.tag`).
        """
        assert world.is_new, "weird state: store would override tags"
        self._ongoing[world.id, world.runid].info.tags.add(tag)

    async def beginrun(self, world: World):
        """Called when begining a run (entering the world object).

        - not ``is_new``: load and cache all related data;
        - yes ``is_new``: default-init cache, ts to now;

        This is not meant to be used outside library code.
        """
        pair = world.id, world.runid
        if world.is_new:
            info = RunInfoFull(time(), world.runid, set(), {})
            self._ongoing.setdefault(pair, _Rc_Info(info))
        elif pair not in self._ongoing:
            run = await self._loadrun(world.runid)
            self._ongoing[pair] = _Rc_Info(run)

        self._ongoing[pair].rc += 1

    async def finishrun(self, world: World):
        """Called uppon finishing a run (exiting the world object).

        - not ``is_new``: related cache is dropped when applicable;
        - yes ``is_new``: save the run to backend;

        This is not meant to be used outside library code.
        """
        pair = world.id, world.runid
        if world.is_new:
            run = self._ongoing[pair].info
            total = sum(len(data) for _, data in run.data.values())
            _logger.info(f"flush {world!r} {len(run.data)} items {total} bytes")
            assert world.runid == run.runid
            await self._storerun(world.id, world.runid, run)
            app = world.app
            await app.hook.submit.trigger(app, world.id, world.runid, run.ts, run.tags)

        self._ongoing[pair].rc -= 1
        if 0 == self._ongoing[pair].rc:
            del self._ongoing[pair]

    async def loadrun(self, runid: str):
        """Public interface to load all the data of a saved run.

        The result is a :class:`RunInfoFull` (contains the ``data``).
        """
        return await self._loadrun(runid)

    async def listruns(
        self,
        id: str,
        /,
        *,
        min_ts: float = 0,
        max_ts: float = 10e10,
        tags: SearchTagSets | None = None,
    ) -> list[RunInfoPartial]:
        """List the saved runs.

        The results are :class:`RunInfoPartial` (contains no ``data``).

        See :meth:`BackendBase.listruns`.
        """
        return await self._backend.listruns(
            id,
            min_ts=min_ts,
            max_ts=max_ts,
            tags=tags or SearchTagSets(set(), set(), set()),
        )

    async def knowntags(self) -> set[str]:
        """All known tags across all run.

        Store backends are expected to cache this set,
        this operation should be rather cheap.
        """
        return await self._backend.knowntags()

    async def __aenter__(self):
        """Delegate to :meth:`BackendBase.__aenter__`."""
        await self._backend.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ):
        """Delegate to :meth:`BackendBase.__aexit__`."""
        await self._backend.__aexit__(exc_type, exc_value, traceback)
