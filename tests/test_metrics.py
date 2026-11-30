import pytest

from music_manager_runtime.metrics import DurationStats, MetricsRecorder, TaskTiming

MS = 1_000_000


def _timing(category: str, duration_ms: int, *, cache_hit: bool) -> TaskTiming:
    return TaskTiming(
        category=category,
        submitted_ns=0,
        started_ns=2 * MS,
        ended_ns=(2 + duration_ms) * MS,
        thread_ns=duration_ms * MS // 2,
        size=1000,
        cache_hit=cache_hit,
        thread_id=1,
    )


@pytest.mark.parametrize(
    ("durations_ms", "expected"),
    [
        ((), (0, 0, 0, 0)),
        ((7,), (1, 7, 7, 7)),
        ((1, 2, 3, 4, 5, 6, 7, 8, 9, 10), (10, 5.5, 9.55, 10)),
    ],
)
def test_duration_stats(
    durations_ms: tuple[int, ...], expected: tuple[float, float, float, float]
) -> None:
    stats = DurationStats.of([duration * MS for duration in durations_ms])
    observed = (stats.count, stats.p50_ms, stats.p95_ms, stats.max_ms)
    assert observed == pytest.approx(expected)


def test_summary_counts_measurements_and_cache_hits() -> None:
    clock = iter([0, 4_000 * MS])
    recorder = MetricsRecorder(workers=2, clock=lambda: next(clock))
    recorder.record_task(_timing("audio", 100, cache_hit=False))
    recorder.record_task(_timing("audio", 300, cache_hit=False))
    recorder.record_task(_timing("audio", 0, cache_hit=True))
    recorder.record_span("sqlite_batch", 5 * MS)
    summary = recorder.summary()
    audio = summary.categories["audio"]
    observed = (
        summary.wall_ms,
        audio.measured.count,
        audio.measured.max_ms,
        audio.cache_hits,
        audio.bytes_measured,
        summary.queue_wait.p50_ms,
        summary.spans["sqlite_batch"].max_ms,
    )
    assert observed == (4000, 2, 300, 1, 2000, 2, 5)


def test_summary_without_workers_reports_zero_utilization() -> None:
    clock = iter([0, 0])
    summary = MetricsRecorder(workers=0, clock=lambda: next(clock)).summary()
    assert (summary.utilization, summary.categories, summary.spans) == (0, {}, {})


def test_log_summary_logs_the_summary_as_json(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = iter([0, 1_000 * MS])
    recorder = MetricsRecorder(workers=1, clock=lambda: next(clock))
    recorder.record_task(_timing("hash", 10, cache_hit=False))
    with caplog.at_level("INFO", logger="music_manager_runtime.metrics"):
        summary = recorder.log_summary()
    assert caplog.records[-1].getMessage() == f"perf {summary.model_dump_json()}"
