from __future__ import annotations

from abc import ABC
from abc import abstractmethod
from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING
from typing import Generic
from typing import Self
from typing import TypeVar
from typing import TypeVarTuple

if TYPE_CHECKING:  # pragma: no cover
    from ..world import World

# _Fn_ = TypeVar("_Fn_", bound=Callable[..., object])
#
#
# def _reload_guard(
#     id: str,
# ) -> Callable[[Callable[[_Fn_], _Fn_]], Callable[[_Fn_], _Fn_]]:
#     """idea: only call function if not reloading or reloading this TODO"""
#     if True or id is ladida:
#         return lambda adder: adder
#     return lambda adder: lambda fn: fn


_P_ = TypeVarTuple("_P_")
_R_ = TypeVar("_R_")


class AlreadyObservedError(Exception):
    def __init__(self, events: type[EventsBase[_R_, *_P_]], id: str):
        super().__init__()
        self.events = events
        self.id = id


class EventsBase(ABC, Generic[_R_, *_P_]):
    """The base class for an event engine.

    An event engine integrates into the life-cycle of its controlling
    :class:`girl.App` in the following broad way:

    - @ :meth:`event` is used to register handlers (:class:`Handler`);
    - the engine is started;
    - event received are dispatched to handlers;
    - the engine is stopped.
    """

    @abstractmethod
    def summary(self) -> str:
        """Mostly free-form summary."""

    @abstractmethod
    def event(self, *a: ..., **ka: ...) -> Callable[
        [Callable[[World, *_P_], _R_]],
        Callable[[World, *_P_], _R_],
    ]:
        """Register an event handler, may be used as a decorator.

        Event may be unique in some criteria: for example two web
        handlers cannot be registers for a same exact endpoint
        (host+path pair). If such duplication happens, :meth:`event`
        must raise :class:`AlreadyObservedError`.

        :raises: AlreadyObservedError
        """

    @abstractmethod
    def handlers(self) -> set[str]:
        """List the ids of registered handlers."""

    @abstractmethod
    def handler(self, id: str) -> Callable[[World, *_P_], _R_]:
        """Retrieve a handler function by id."""

    @abstractmethod
    def args_from_store(self, world: World) -> tuple[World, *_P_]:
        """Make args that can be passed to a handler function."""

    @abstractmethod
    def args_from_data(self, world: World, *a: ..., **ka: ...) -> tuple[World, *_P_]:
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
