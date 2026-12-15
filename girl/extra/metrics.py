from __future__ import annotations

import json
import sys
from abc import ABC
from collections.abc import Callable
from collections.abc import Generator
from dataclasses import dataclass
from dataclasses import field
from dataclasses import fields
from pathlib import PurePath
from time import time

from ..app import App
from ..events.web import Request
from ..world import World
from . import procs


@dataclass(frozen=True, slots=True)
class _BaseMetric(ABC):
    init: float
    unit: str | None
    help: str

    @property
    def type(self):
        return type(self).__name__.lower()[1:-6]

    _labelled_values: dict[
        str,  # the key is the content of {} in the openmetrics format
        tuple[dict[str, str], float],
    ] = field(default_factory=dict)

    def edit(self, f: Callable[[float], float], **labels: str):
        """Edit the value (inplace) for the associated labels."""
        assert all(map(str.isidentifier, labels))
        k = ",".join(f"{k}={json.dumps(labels[k])}" for k in sorted(labels))
        if k:
            k = f"{{{k}}}"
        labels, v = self._labelled_values.get(k, (labels, self.init))
        self._labelled_values[k] = labels, f(v)

    def lines(self, prefix: str, name: str):
        """Yields the OpenMetrics formated lines.

        Like::

            # HELP name help
            # TYPE name type
            prefix_name{key="label"} value
            prefix_name{key="label"} value
        """
        if self._labelled_values:
            yield f"# HELP {prefix}{name} {self.help}\n"
            yield f"# TYPE {prefix}{name} {self.type}\n"
            if self.unit:
                yield f"# UNIT {prefix}{name} {self.type}\n"
            for labelss, value in self._labelled_values.items():
                yield f"{prefix}{name}{labelss} {value}\n"


class _GaugeMetric(_BaseMetric):
    __slots__ = ()

    def set(self, v: float, **labels: str):
        self.edit(lambda _: v, **labels)


class _CounterMetric(_BaseMetric):
    __slots__ = ()

    def inc(self, by: float = 1, **labels: str):
        self.edit(lambda p: p + by, **labels)

    def dec(self, by: float = 1, **labels: str):
        self.edit(lambda p: p - by, **labels)


@dataclass(frozen=True, slots=True)
class _MetricList:
    # fmt: off; (to have them single line); these must be kept sorted by name
    python_info: _GaugeMetric                  = field(init=False, default_factory=lambda: _GaugeMetric(1, None, "runtime"))
    known_tags_total: _GaugeMetric             = field(init=False, default_factory=lambda: _GaugeMetric(0, None, "known tags count total"))
    run_duration_seconds_total: _CounterMetric = field(init=False, default_factory=lambda: _CounterMetric(0, "seconds", "total of end-start for runs of event id (0 at restart)"))
    run_last_timestamp_seconds: _GaugeMetric   = field(init=False, default_factory=lambda: _GaugeMetric(0, "seconds", "timestamp of end of last run of event id"))
    run_store_total: _CounterMetric            = field(init=False, default_factory=lambda: _CounterMetric(0, None, "nb of runs in-store for the associated event id"))
    run_total: _CounterMetric                  = field(init=False, default_factory=lambda: _CounterMetric(0, None, "nb of runs for the associated event id (0 at restart)"))
    start_timestamp_seconds: _GaugeMetric      = field(init=False, default_factory=lambda: _GaugeMetric(0, "seconds", "time since start (the app's start time)"))
    up: _GaugeMetric                           = field(init=False, default_factory=lambda: _GaugeMetric(1, None, "1"))
    # fmt: on


class Metrics:
    """ """

    def __init__(self, app: App, bind: str | PurePath, path: str, prefix: str = "app_"):
        if not prefix.endswith("_"):
            raise ValueError(f"prefix should end with '_' (got {prefix!r})")

        self._prefix = prefix
        self._m = _MetricList()
        self._m.python_info.set(1, version=sys.version, executable=sys.executable)
        self._m.up.set(1)

        app.hook.start(self._start_hook)
        app.hook.submit(self._submit_hook)
        app.web.event(bind, "GET", path)(self._serve_metrics)

    def unhook(self, app: App):
        """Metrics will still be served, but not updated anymore."""
        app.hook.start.remove(self._start_hook)
        app.hook.submit.remove(self._submit_hook)

    def metrics(self) -> Generator[str]:
        """Yields the OpenMetrics formated lines.

        (See :meth:`_BaseMetric.lines`.)
        """
        for f in fields(self._m):
            m: _BaseMetric = getattr(self._m, f.name)
            yield from m.lines(self._prefix, f.name)
        yield "# EOF\n"

    async def _start_hook(self, app: App):
        self._m.start_timestamp_seconds.set(time())
        events = await procs.lsevents(app=app)
        for id, runs in events.items():
            self._m.run_store_total.inc(len(runs), id=id)

    async def _submit_hook(
        self, _app: App, id: str, _runid: str, ts: float, _tags: set[str]
    ):
        self._m.run_duration_seconds_total.inc(time() - ts, id=id)
        self._m.run_last_timestamp_seconds.set(ts, id=id)
        self._m.run_store_total.inc(id=id)
        self._m.run_total.inc(id=id)

    async def _serve_metrics(self, world: World, req: Request):
        self._m.known_tags_total.set(len(await procs.lstags(app=world.app)))
        return req.respond(body="".join(self.metrics()).encode())
