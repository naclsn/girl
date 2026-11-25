import asyncio

from pytest import raises

from girl.extra.procs import Interact

from . import utils


@utils.sync
async def test_interact_basic_sync():
    def sync_ucode(io: Interact):
        io.write("hi ")
        io.flush()
        name = io.readline()
        io.writelines([name] * 4)

    tio = utils.mkio("hello\n")

    # this user code forgets to flush, writelines doesn't show yet
    await asyncio.to_thread(sync_ucode, tio.io)
    assert tio.lines_out == "hi "

    # no sync op on same thread
    with raises(BlockingIOError, match="would deadlock"):
        tio.io.flush()

    # closing also flushes, now the writelines shows
    await asyncio.to_thread(tio.io.close)
    assert tio.lines_out == "hi hello\nhello\nhello\nhello\n"


@utils.sync
async def test_interact_basic_async():
    tio = utils.mkio("hello\n")

    tio.io.write("hi ")
    await tio.io.drain()
    name = await tio.io.areadline()
    assert tio.lines_out == "hi "
    assert name == "hello\n"
