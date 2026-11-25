import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from functools import cached_property
from functools import wraps
from typing import ParamSpec
from typing import TypeVar

from girl.extra.procs import Interact


class mkio:
    def __init__(self, lines: str | list[str] = ""):
        self.lines_in: str = "".join(lines) if isinstance(lines, list) else lines
        self.lines_out: str = ""

    async def abreadline(self):
        s, _, self.lines_in = self.lines_in.partition("\n")
        return s.encode() + b"\n"

    async def abwriteflush(self, b: bytes):
        self.lines_out += b.decode()

    @cached_property
    def io(self):
        "rem: must be called in async context (needs running loop)"
        return Interact(self.abreadline, self.abwriteflush)


_P_ = ParamSpec("_P_")
_R_ = TypeVar("_R_")


def sync(f: Callable[_P_, Awaitable[_R_]]) -> Callable[_P_, _R_]:
    """asyncio.run as a decorator, basically just
    ``@(lambda f: lambda *a, **ka: asyncio.run(f(*a, **ka)))``"""

    @wraps(f)
    def w(*a: _P_.args, **ka: _P_.kwargs):
        return asyncio.run(f(*a, **ka))

    return w
