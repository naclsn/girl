import asyncio
from os import environ  # for PYTEST_CURRENT_TEST

from pytest import mark

from girl.app import App
from girl.gbits import Hook


def disjoint(a: range, b: range):
    return a.stop < b.start or b.stop < a.start


def concurrent(a: range, b: range):
    return b.start in a or a.stop in b or a.start in b or b.stop in a


class graph:
    def __init__(self, when: Hook[None]):
        self._h = when
        self._now = 0
        self.order = list[str]()
        self.times = dict[str, range]()
        self._fs = dict[str, Hook[None].Fn_]()

    def tl(self, names: set[str] | None):
        return {self._fs[name] for name in names or ()}

    def cue(
        self,
        name: str,
        /,
        *,
        failing: bool = False,
        before: set[str] | None = None,
        after: set[str] | None = None,
        failed: set[str] | None = None,
    ):
        @self._h(before=self.tl(before), after=self.tl(after), failed=self.tl(failed))
        async def f():
            self.order.append(name)
            start = self._now
            self._now += 1
            await asyncio.sleep(0)
            self.times[name] = range(start, self._now)
            self._now += 1
            if failing:
                raise RuntimeError

        tname = environ["PYTEST_CURRENT_TEST"].split(":")[-1].split()[0]
        f.__qualname__ = f"{tname}.{name}"
        f.__name__ = name
        self._fs[name] = f
        return f


@mark.asyncio
async def test_simple_bidoof():
    when = Hook[None]()
    g = graph(when)
    g.cue("first")
    g.cue("firster", before={"first"})
    _, ok, ko, no = await when.trigger()
    assert ok == g.tl({"first", "firster"})
    assert not ko
    assert not no
    assert g.order == ["firster", "first"]
    assert disjoint(g.times["first"], g.times["firster"])


@mark.asyncio
async def test_simpler():
    when = Hook[None]()
    g = graph(when)
    g.cue("meow")
    await when.trigger()
    assert g.order == ["meow"]


@mark.asyncio
async def test_gone_meme():
    when = Hook[None]()

    async def buying(): ...
    @when(after=buying)
    async def milk(): ...

    _, ok, ko, no = await when.trigger()
    # not @when buying, nothing happened
    assert not ok and not ko
    assert no == {milk}


@mark.asyncio
async def test_add_remove():
    when = Hook[None]()

    @when
    async def poop(): ...

    when.remove(poop)
    _, ok, ko, no = await when.trigger()
    assert not ok and not ko and not no


@mark.asyncio
async def test_concurrent():
    when = Hook[None]()
    #    top
    #   /   \
    # left right
    #   \   /
    #    bot
    g = graph(when)
    g.cue("top")
    g.cue("left", after={"top"})
    g.cue("right", after={"top"})
    g.cue("bot", after={"left", "right"})
    await when.trigger()
    assert disjoint(g.times["top"], g.times["left"])
    assert disjoint(g.times["top"], g.times["right"])
    assert disjoint(g.times["top"], g.times["bot"])
    assert concurrent(g.times["left"], g.times["right"])
    assert disjoint(g.times["left"], g.times["bot"])
    assert disjoint(g.times["right"], g.times["bot"])


@mark.asyncio
async def test_complex_ig():
    when = Hook[None]()
    # a -> b -> c (raises) -> d
    #  \         `-> e (failed=c) =`------> f
    #   `-> i ----- -- -   \       - -- -----`-> g -> j
    #     h ----- -- -    ( `-> k )    - -- -----^
    g = graph(when)
    g.cue("a")
    g.cue("b", after={"a"})
    g.cue("c", failing=True, after={"b"})
    g.cue("d", after={"c"})
    g.cue("k")
    g.cue("e", failed={"c"}, before={"k"})
    g.cue("f", after={"c", "d", "e"})
    g.cue("g", after={"a", "f"})
    g.cue("h", before={"g"})
    g.cue("i", after={"a"}, before={"g"})
    g.cue("j", after={"g"})
    _, ok, ko, no = await when.trigger()
    assert ok | ko | no == g.tl(set("abcdefghijk"))
    assert ok == g.tl(set("abehik"))
    assert ko == g.tl({"c"})
    assert no == g.tl(set("dfgj"))
    assert g.order[0] in set("ah")
    assert g.order[-1] in set("ihk")
    assert concurrent(g.times["a"], g.times["h"])


@mark.asyncio
async def test_failure_that_fails():
    when = Hook[None]()
    g = graph(when)
    g.cue("attempt", failing=True)
    g.cue("recover", failed={"attempt"})
    _, ok, ko, no = await when.trigger()
    assert ok == g.tl({"recover"})
    assert ko == g.tl({"attempt"})
    assert not no
    assert g.order == ["attempt", "recover"]


@mark.asyncio
async def test_failure_that_doesnt():
    when = Hook[None]()
    g = graph(when)
    g.cue("attempt", failing=False)
    g.cue("recover", failed={"attempt"})
    _, ok, ko, no = await when.trigger()
    assert ok == g.tl({"attempt"})
    assert not ko
    assert no == g.tl({"recover"})
    assert g.order == ["attempt"]


@mark.asyncio
async def test_failure_or_success():
    when = Hook[None]()
    g = graph(when)
    g.cue("attempt_fail", failing=True)
    g.cue("attempt_succ", failing=False)
    # it's not an 'and', it's an 'or'!
    g.cue("recover", after={"attempt_succ"}, failed={"attempt_fail"})
    _, ok, ko, no = await when.trigger()
    assert ok == g.tl({"attempt_succ", "recover"})
    assert ko == g.tl({"attempt_fail"})
    assert not no
    assert g.order[-1] == "recover"
    assert concurrent(g.times["attempt_fail"], g.times["attempt_succ"])


@mark.asyncio
async def test_cyclic_deadlock():
    async def circle(): ...
    async def square(): ...
    async def triangle(): ...

    when = Hook[None]()
    when(after={circle})(triangle)
    when(after={square})(circle)
    when(after={triangle})(square)
    _, ok, ko, no = await when.trigger()
    assert not ok
    assert not ko
    assert no == {circle, square, triangle}


@mark.asyncio
async def test_app_hook_override():
    app = App(None)  # pyright: ignore[reportArgumentType]

    @app.hook.status
    async def fails(_: App):
        assert False

    @app.hook.status
    async def fast(ahh: App):
        assert app is ahh

    @app.hook.status
    async def fricks(_: App):
        await asyncio.sleep(1)

    app.settings["hook_triggers_timeouts"] = {"status": 0.1}
    await app.hook.status.trigger(app)
