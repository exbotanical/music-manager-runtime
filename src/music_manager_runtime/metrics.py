import logging
import resource
import statistics
import time
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, Self

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

log = logging.getLogger(__name__)

NANOSECONDS_PER_MILLISECOND = 1_000_000
MILLISECONDS_PER_SECOND = 1000
PERCENTILES = 100


class SpanRecorder(Protocol):
    def record_span(self, name: str, duration_ns: int) -> None: ...


@dataclass(frozen=True, slots=True)
class TaskTiming:
    """One task's timestamps; a task served from a cache counts only as a hit."""

    category: str
    submitted_ns: int
    started_ns: int
    ended_ns: int
    thread_ns: int
    size: int
    cache_hit: bool
    thread_id: int


class DurationStats(BaseModel):
    count: int
    p50_ms: float
    p95_ms: float
    max_ms: float

    @classmethod
    def of(cls, durations_ns: Sequence[int]) -> Self:
        if not durations_ns:
            return cls(count=0, p50_ms=0, p95_ms=0, max_ms=0)
        cuts = statistics.quantiles(durations_ns, n=PERCENTILES, method="inclusive")
        return cls(
            count=len(durations_ns),
            p50_ms=_ms(cuts[49]),
            p95_ms=_ms(cuts[94]),
            max_ms=_ms(max(durations_ns)),
        )


class CategoryStats(BaseModel):
    measured: DurationStats
    cpu: DurationStats
    cache_hits: int
    bytes_measured: int


class PerfSummary(BaseModel):
    workers: int
    wall_ms: float
    cpu_self_ms: float
    cpu_children_ms: float
    utilization: float
    max_rss_kib: int
    children_max_rss_kib: int
    queue_wait: DurationStats
    categories: dict[str, CategoryStats]
    spans: dict[str, DurationStats]


class MetricsRecorder:
    """Aggregates the timings that workers return; only the main thread calls it."""

    def __init__(
        self, workers: int, clock: Callable[[], int] = time.perf_counter_ns
    ) -> None:
        self._workers: int = workers
        self._clock: Callable[[], int] = clock
        self._started_ns: int = clock()
        self._self_start: resource.struct_rusage = resource.getrusage(
            resource.RUSAGE_SELF
        )
        self._children_start: resource.struct_rusage = resource.getrusage(
            resource.RUSAGE_CHILDREN
        )
        self._measured: defaultdict[str, array[int]] = defaultdict(lambda: array("q"))
        self._cpu: defaultdict[str, array[int]] = defaultdict(lambda: array("q"))
        self._waits: array[int] = array("q")
        self._hits: Counter[str] = Counter()
        self._bytes: Counter[str] = Counter()
        self._spans: defaultdict[str, array[int]] = defaultdict(lambda: array("q"))

    def record_task(self, timing: TaskTiming) -> None:
        log.debug("task %s", timing)
        self._waits.append(timing.started_ns - timing.submitted_ns)
        if timing.cache_hit:
            self._hits[timing.category] += 1
            _ = self._measured[timing.category]
            return
        self._measured[timing.category].append(timing.ended_ns - timing.started_ns)
        self._cpu[timing.category].append(timing.thread_ns)
        self._bytes[timing.category] += timing.size

    def record_span(self, name: str, duration_ns: int) -> None:
        self._spans[name].append(duration_ns)

    def summary(self) -> PerfSummary:
        wall_ms = _ms(self._clock() - self._started_ns)
        own = resource.getrusage(resource.RUSAGE_SELF)
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu_self_ms = _cpu_ms(own) - _cpu_ms(self._self_start)
        cpu_children_ms = _cpu_ms(children) - _cpu_ms(self._children_start)
        capacity_ms = wall_ms * self._workers
        return PerfSummary(
            workers=self._workers,
            wall_ms=wall_ms,
            cpu_self_ms=cpu_self_ms,
            cpu_children_ms=cpu_children_ms,
            utilization=(cpu_self_ms + cpu_children_ms) / capacity_ms
            if capacity_ms
            else 0,
            max_rss_kib=own.ru_maxrss,
            children_max_rss_kib=children.ru_maxrss,
            queue_wait=DurationStats.of(self._waits),
            categories={
                name: CategoryStats(
                    measured=DurationStats.of(durations),
                    cpu=DurationStats.of(self._cpu[name]),
                    cache_hits=self._hits[name],
                    bytes_measured=self._bytes[name],
                )
                for name, durations in sorted(self._measured.items())
            },
            spans={
                name: DurationStats.of(span)
                for name, span in sorted(self._spans.items())
            },
        )

    def log_summary(self) -> PerfSummary:
        summary = self.summary()
        log.info("perf %s", summary.model_dump_json())
        return summary


def _ms(nanoseconds: float) -> float:
    return nanoseconds / NANOSECONDS_PER_MILLISECOND


def _cpu_ms(usage: resource.struct_rusage) -> float:
    return (usage.ru_utime + usage.ru_stime) * MILLISECONDS_PER_SECOND
