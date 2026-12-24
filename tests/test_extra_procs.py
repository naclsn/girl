import asyncio
from functools import cached_property

from pytest import mark
from pytest import raises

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


@mark.asyncio
async def test_interact_basic_sync():
    def sync_ucode(io: Interact):
        io.write("hi ")
        io.flush()
        name = io.readline()
        io.writelines([name] * 4)

    tio = mkio("hello\n")

    # this user code forgets to flush, writelines doesn't show yet
    await asyncio.to_thread(sync_ucode, tio.io)
    assert tio.lines_out == "hi "

    # no sync op on same thread
    with raises(BlockingIOError, match="would deadlock"):
        tio.io.flush()

    # closing also flushes, now the writelines shows
    await asyncio.to_thread(tio.io.close)
    assert tio.lines_out == "hi hello\nhello\nhello\nhello\n"


@mark.asyncio
async def test_interact_basic_async():
    tio = mkio("hello\n")

    tio.io.write("hi ")
    await tio.io.drain()
    name = await tio.io.areadline()
    assert tio.lines_out == "hi "
    assert name == "hello\n"
