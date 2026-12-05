from __future__ import annotations

import json
import os.path
from abc import ABC
from abc import abstractmethod
from functools import cached_property
from pathlib import Path
from pathlib import PurePath
from typing import TYPE_CHECKING
from typing import override

if TYPE_CHECKING:  # pragma: no cover
    from ..world import World


# see https://stackoverflow.com/a/61689743
class _ProxyPath(type(PurePath()), ABC):
    """Internal ABC over :class:`PurePath`.

    A concret instance of this can be obtained through the :attr:`World.file`
    proxy, see :class:`FileProxy`.
    """

    __slots__ = ()
    # this not an actual instance attribute: FileProxy creates its own
    # subclass with a class-static attribute _proxy (hence not in __slots__)
    _proxy: FileProxy

    def read_bytes(self):
        return self._proxy.read_bytes(str(self))

    def write_bytes(self, data: bytes):
        self._proxy.write_bytes(str(self), data)

    def read_text(self):
        return self._proxy.read_text(str(self))

    def write_text(self, data: str):
        self._proxy.write_text(str(self), data)

    def read_json(self):
        """Open the file in text mode, load it, and close the file."""
        return self._proxy.read_json(str(self))

    def write_json(self, data: object):
        """Open the file in write mode, dump to it, and close the file."""
        self._proxy.write_json(str(self), data)

    # this base class declares __slots__ = (), so the cached_property
    # can only work if the child class has a __dict__ (or no __slots__)
    @cached_property
    def raw(self):  # pragma: no cover
        """A vanilla pathlib :class:`Path` object.

        Fs interaction through this object cannot be tracked.
        """
        return Path(self)


class FileProxy(ABC):
    """Proxies file system related accesses (see :class:`World`).

    Internally uses derivatives of ABC :class:`_ProxyPath`, use
    :meth:`__call__`::

        f = world.file("./README.txt")
        _ = f.read_text()
    """

    __slots__ = ("RunPath",)

    def __init__(self, world: World):
        # no __slots__ in child class, see .raw property of ABC
        self.RunPath = type("RunPath", (_ProxyPath,), {"_proxy": self})

    async def close(self): ...

    @abstractmethod
    def read_bytes(self, path: str) -> bytes: ...  # pragma: no cover

    @abstractmethod
    def write_bytes(self, path: str, data: bytes): ...  # pragma: no cover

    def read_text(self, path: str):
        return self.read_bytes(path).decode()

    def write_text(self, path: str, data: str):
        self.write_bytes(path, data.encode())

    def read_json(self, path: str):
        """Open the file in text mode, load it, and close the file."""
        return json.loads(self.read_text(path))

    def write_json(self, path: str, data: object):
        """Open the file in write mode, dump to it, and close the file."""
        self.write_text(path, json.dumps(data))

    def __call__(self, *path_bits: str | PurePath):
        """Make an associated :class:`pathlib.Path`-like.

        Reads through the returned object will be properly tracked for
        future inspections or replays.
        """
        return self.RunPath(*path_bits)


class StoringFileProxy(FileProxy):
    __slots__ = ("_world",)

    def __init__(self, world: World):
        super().__init__(world)
        self._world = world

    @override
    def read_bytes(self, path: str) -> bytes:
        with open(path, "rb") as f:
            data = f.read()
        self._world.app.store.store(self._world, os.path.abspath(path), data)
        return data

    @override
    def write_bytes(self, path: str, data: bytes):
        with open(path, "wb") as f:
            f.write(data)


class LoadingFileProxy(FileProxy):
    __slots__ = ("_world",)

    def __init__(self, world: World):
        super().__init__(world)
        self._world = world

    @override
    def read_bytes(self, path: str) -> bytes:
        return self._world.app.store.load(self._world, os.path.abspath(path))

    @override
    def write_bytes(self, path: str, data: bytes):
        pass
