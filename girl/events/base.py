from __future__ import annotations

from abc import ABC
from abc import abstractmethod
from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING
from typing import Any
from typing import Self

if TYPE_CHECKING:  # pragma: no cover
    from ..world import World


class AlreadyObservedError[R, *P](Exception):
    def __init__(self, events: type[EventsBase[R, *P]], id: str):
        super().__init__()
        self.events = events
        self.id = id


class EventsBase[R, *P](ABC):
    """The base class for an event engine.

    An event engine integrates into the life-cycle of its controlling
    :class:`girl.app.App` in the following broad way:

    - @ :meth:`event` is used to register handlers function;
    - the engine is started;
    - event received are dispatched to handlers;
    - the engine is stopped.
    """

    type Handler_ = Callable[[World, *P], R]
    type C_ = tuple[tuple[Any, ...], dict[str, Any]]

    @abstractmethod
    def summary(self) -> str:
        """Mostly free-form summary."""

    @abstractmethod
    def event(self, *a: ..., **ka: ...) -> Callable[[Handler_], Handler_]:
        """Register an event handler, may be used as a decorator.

        Event may be unique in some criteria: for example two web
        handlers cannot be registers for a same exact endpoint
        (host+path pair). If such duplication happens, :meth:`event`
        must raise :class:`AlreadyObservedError`.

        :raises AlreadyObservedError: already observed.
        """

    @abstractmethod
    def handlers(self) -> set[str]:
        """List the ids of registered handlers."""

    @abstractmethod
    def handler(self, id: str) -> Handler_:
        """Retrieve a handler function by id.

        :raises KeyError: handler not found.
        """

    @abstractmethod
    def handler_conf(self, id: str) -> C_:
        """Retrieve a handler's configuration.

        Note that for example feeding this result to :meth:`event`
        should always raise :class:`AlreadyObservedError`.

        :raises KeyError: handler not found.
        """

    @abstractmethod
    def args_from_store(self, world: World) -> tuple[World, *P]:
        """Make args that can be passed to a handler function."""

    @abstractmethod
    def args_from_data(self, world: World, *a: ..., **ka: ...) -> tuple[World, *P]:
        """Make args that can be passed to a handler function."""

    @abstractmethod
    async def __aenter__(self) -> Self:
        """Called to start the engine.

        Prepare, setup and start anything the engine needs.
        """

    @abstractmethod
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ):
        """Called to stop the engine.

        Inflight runs may be terminated (eg. a :class:`TimeoutError`).
        """
