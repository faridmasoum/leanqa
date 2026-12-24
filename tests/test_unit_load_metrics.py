"""Direct tests of the load-test statistics: percentiles, buckets, windows, sampling and the timeline."""

from __future__ import annotations

import pytest

from leanqa.load import metrics as metrics_module
from leanqa.load.metrics import Bucket, Metrics, failed, percentile


class Clock:
    """A clock the test moves by hand, so a "second" of the load test is whatever the test says it is."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def at(self, second: float) -> None:
        self.now = 100.0 + second


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def metrics(clock: Clock) -> Metrics:
    return Metrics(clock=clock)


# --- percentile ---------------------------------------------------------------------------------------------------
def test_percentile_of_no_values_is_none():
    assert percentile([], 0.5) is None


def test_percentile_of_one_value_is_that_value_for_any_share():
    assert [percentile([42.0], s) for s in (0.0, 0.5, 0.99, 1.0)] == [42.0] * 4


def test_percentile_picks_the_nearest_rank_of_the_sorted_values():
    values = [5.0, 1.0, 4.0, 2.0, 3.0]  # unsorted on purpose
    assert percentile(values, 0.0) == 1.0
    assert percentile(values, 0.5) == 3.0
    assert percentile(values, 0.75) == 4.0
    assert percentile(values, 1.0) == 5.0


def test_percentile_does_not_reorder_the_list_it_is_given():
    values = [3.0, 1.0, 2.0]
    percentile(values, 0.5)
    assert values == [3.0, 1.0, 2.0]


def test_percentile_clamps_shares_outside_zero_to_one():
    values = [1.0, 2.0, 3.0]
    assert percentile(values, -0.5) == 1.0
    assert percentile(values, 7.0) == 3.0


def test_percentile_on_a_hundred_values_gives_the_expected_ranks():
    values = [float(i) for i in range(1, 101)]
    assert (percentile(values, 0.95), percentile(values, 0.99), percentile(values, 1.0)) == (95.0, 99.0, 100.0)


# --- failed -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("status, expected", [
    (0, True), (200, False), (204, False), (301, False), (399, False), (400, True), (401, True), (404, True),
    (429, False), (499, True), (500, True), (503, True),
])
def test_status_counts_as_failed_unless_it_is_a_success_a_redirect_or_a_rate_limit(status, expected):
    assert failed(status) is expected


# --- recording ----------------------------------------------------------------------------------------------------
def test_a_new_bucket_is_empty():
    assert Bucket() == Bucket(requests=0, failed=0, limited=0, statuses={}, errors={}, latencies=[], seen=0, users=0, stage=0)


def test_recording_counts_requests_failures_and_rate_limits_separately(metrics):
    for status in (200, 200, 429, 500, 0, 404):
        metrics.record(10.0, status)
    bucket = metrics.buckets[0]
    assert (bucket.requests, bucket.failed, bucket.limited) == (6, 3, 1)
    assert bucket.statuses == {200: 2, 429: 1, 500: 1, 0: 1, 404: 1}


def test_requests_land_in_the_bucket_of_the_second_they_were_recorded_in(metrics, clock):
    metrics.record(1.0, 200)
    clock.at(0.99)
    metrics.record(2.0, 200)
    clock.at(1.0)
    metrics.record(3.0, 200)
    clock.at(3.5)
    metrics.record(4.0, 200)
    assert {s: b.requests for s, b in metrics.buckets.items()} == {0: 2, 1: 1, 3: 1}


def test_the_first_rate_limit_is_remembered_with_its_second_and_a_copy_of_the_headers(metrics, clock):
    clock.at(4)
    headers = {"server": "edge", "retry-after": "5"}
    metrics.record(5.0, 429, headers=headers)
    headers["server"] = "changed later"
    clock.at(9)
    metrics.record(5.0, 429, headers={"server": "other"})
    assert metrics.first_limited == {"second": 4, "headers": {"server": "edge", "retry-after": "5"}}


def test_a_rate_limit_without_headers_is_remembered_with_an_empty_header_dict(metrics):
    metrics.record(5.0, 429)
    assert metrics.first_limited == {"second": 0, "headers": {}}


def test_no_rate_limit_leaves_first_limited_unset(metrics):
    metrics.record(5.0, 500)
    assert metrics.first_limited is None


def test_errors_are_counted_by_text_and_cut_at_120_characters(metrics):
    metrics.record(1.0, 0, "timeout")
    metrics.record(1.0, 0, "timeout")
    metrics.record(1.0, 0, "x" * 300)
    assert metrics.buckets[0].errors == {"timeout": 2, "x" * 120: 1}


def test_an_error_text_is_counted_even_when_the_status_is_a_success(metrics):
    metrics.record(1.0, 200, "slow body")
    bucket = metrics.buckets[0]
    assert (bucket.errors, bucket.failed) == ({"slow body": 1}, 0)


def test_latencies_beyond_the_per_second_cap_stay_capped_and_come_from_the_offered_values(metrics, monkeypatch):
    monkeypatch.setattr(metrics_module, "SAMPLE_PER_SECOND", 10)
    for value in range(1000):
        metrics.record(float(value), 200)
    bucket = metrics.buckets[0]
    assert (bucket.requests, bucket.seen, len(bucket.latencies)) == (1000, 1000, 10)
    assert set(bucket.latencies) <= {float(v) for v in range(1000)}
    assert max(bucket.latencies) >= 10.0  # later values replaced some of the first ten


def test_the_latency_sample_keeps_everything_while_under_the_cap(metrics):
    for value in (3.0, 1.0, 2.0):
        metrics.record(value, 200)
    assert metrics.buckets[0].latencies == [3.0, 1.0, 2.0]


def test_mark_sets_users_and_stage_on_the_current_second_only(metrics, clock):
    metrics.mark(users=5, stage=1)
    clock.at(2)
    metrics.mark(users=20, stage=2)
    assert (metrics.buckets[0].users, metrics.buckets[0].stage) == (5, 1)
    assert (metrics.buckets[2].users, metrics.buckets[2].stage) == (20, 2)


# --- window / total / last ---------------------------------------------------------------------------------------
def test_a_window_without_any_samples_is_all_zeros_and_none(metrics):
    assert metrics.window(0, 0) == {
        "seconds": 1, "requests": 0, "rps": 0.0, "failed": 0, "limited": 0, "error_rate": 0.0,
        "p50_ms": None, "p95_ms": None, "p99_ms": None, "max_ms": None, "users": 0, "statuses": {}, "errors": {},
    }


def test_total_of_a_metrics_object_that_recorded_nothing_is_the_empty_window(metrics):
    assert metrics.total() == metrics.window(0, 0)
    assert metrics.timeline() == []


def test_one_sample_has_every_percentile_equal_to_it(metrics):
    metrics.record(12.34, 200)
    total = metrics.total()
    assert (total["p50_ms"], total["p95_ms"], total["p99_ms"], total["max_ms"]) == (12.3, 12.3, 12.3, 12.3)
    assert (total["requests"], total["rps"], total["error_rate"]) == (1, 1.0, 0.0)


def test_when_every_request_failed_the_error_rate_is_one(metrics):
    for _ in range(4):
        metrics.record(50.0, 0, "refused")
    total = metrics.total()
    assert (total["failed"], total["error_rate"], total["statuses"], total["errors"]) == (4, 1.0, {"0": 4}, {"refused": 4})


def test_rate_limited_requests_are_not_failures_in_the_error_rate(metrics):
    for status in (200, 429, 429, 200):
        metrics.record(5.0, status)
    total = metrics.total()
    assert (total["limited"], total["failed"], total["error_rate"]) == (2, 0, 0.0)


def test_rates_are_rounded_to_one_decimal_and_the_error_rate_to_four(metrics, clock):
    for second in range(3):
        clock.at(second)
        for _ in range(3 if second == 0 else 2):
            metrics.record(1.0, 200)
    metrics.record(1.0, 500)
    total = metrics.total()
    assert (total["seconds"], total["requests"], total["rps"]) == (3, 8, 2.7)
    assert total["error_rate"] == 0.125
    clock.at(3)
    for status in (500, 200, 200):
        metrics.record(1.0, status)
    assert metrics.window(3, 3)["error_rate"] == 0.3333


def test_latency_figures_are_rounded_to_one_decimal(metrics):
    metrics.record(10.04, 200)
    metrics.record(10.06, 200)
    total = metrics.total()
    assert (total["p50_ms"], total["max_ms"]) == (10.0, 10.1)


def test_a_window_merges_latencies_statuses_and_errors_of_all_its_seconds(metrics, clock):
    metrics.record(10.0, 200)
    metrics.record(30.0, 500, "boom")
    clock.at(1)
    metrics.record(20.0, 200)
    metrics.record(40.0, 500, "boom")
    clock.at(2)
    metrics.record(999.0, 200)  # outside the window
    window = metrics.window(0, 1)
    assert (window["seconds"], window["requests"], window["failed"]) == (2, 4, 2)
    assert (window["p50_ms"], window["max_ms"]) == (30.0, 40.0)
    assert window["statuses"] == {"200": 2, "500": 2} and window["errors"] == {"boom": 2}


def test_window_bounds_are_inclusive(metrics, clock):
    for second in range(5):
        clock.at(second)
        metrics.record(float(second), 200)
    assert metrics.window(1, 3)["requests"] == 3
    assert metrics.window(2, 2)["requests"] == 1


def test_a_window_that_ends_before_it_starts_counts_one_second_and_nothing_else(metrics):
    metrics.record(1.0, 200)
    window = metrics.window(5, 2)
    assert (window["seconds"], window["requests"], window["rps"]) == (1, 0, 0.0)


def test_seconds_without_requests_still_count_towards_the_rate(metrics, clock):
    metrics.record(1.0, 200)
    clock.at(9)
    metrics.record(1.0, 200)
    total = metrics.total()
    assert (total["seconds"], total["requests"], total["rps"]) == (10, 2, 0.2)


def test_statuses_are_listed_in_numeric_order_as_text_keys(metrics):
    for status in (500, 200, 429, 0, 404, 100):
        metrics.record(1.0, status)
    assert list(metrics.total()["statuses"]) == ["0", "100", "200", "404", "429", "500"]


def test_only_the_five_most_frequent_errors_are_reported_most_frequent_first(metrics):
    for index, repeats in enumerate((1, 6, 3, 5, 2, 4, 7)):
        for _ in range(repeats):
            metrics.record(1.0, 0, f"error-{index}")
    assert list(metrics.total()["errors"].items()) == [
        ("error-6", 7), ("error-1", 6), ("error-3", 5), ("error-5", 4), ("error-2", 3)]


def test_users_in_a_window_is_the_highest_value_marked_in_it(metrics, clock):
    metrics.record(1.0, 200)
    metrics.mark(users=10, stage=0)
    clock.at(1)
    metrics.mark(users=40, stage=1)
    clock.at(2)
    metrics.mark(users=25, stage=1)
    assert metrics.window(0, 2)["users"] == 40
    assert metrics.window(2, 2)["users"] == 25


def test_last_looks_at_the_most_recent_seconds_including_the_current_one(metrics, clock):
    for second in range(6):
        clock.at(second)
        metrics.record(1.0, 200 if second < 3 else 500)
    last = metrics.last(2)
    assert (last["seconds"], last["requests"], last["failed"]) == (2, 2, 2)


def test_last_does_not_reach_back_before_the_start_of_the_test(metrics, clock):
    metrics.record(1.0, 200)
    clock.at(1)
    metrics.record(1.0, 200)
    last = metrics.last(60)
    assert (last["seconds"], last["requests"]) == (2, 2)


def test_second_is_whole_seconds_since_the_metrics_were_created(metrics, clock):
    assert metrics.second() == 0
    clock.at(2.999)
    assert metrics.second() == 2


# --- timeline -----------------------------------------------------------------------------------------------------
def test_the_timeline_has_one_row_per_second_with_the_chart_fields(metrics, clock):
    metrics.mark(users=3, stage=1)
    metrics.record(10.0, 200)
    metrics.record(20.0, 429)
    clock.at(2)
    metrics.record(30.0, 500)
    assert metrics.timeline() == [
        {"t": 0, "users": 3, "rps": 2.0, "p95_ms": 20.0, "error_rate": 0.0, "limited": 1},
        {"t": 1, "users": 0, "rps": 0.0, "p95_ms": None, "error_rate": 0.0, "limited": 0},
        {"t": 2, "users": 0, "rps": 1.0, "p95_ms": 30.0, "error_rate": 1.0, "limited": 0},
    ]


def test_a_long_test_is_grouped_into_steps_so_the_timeline_stays_within_the_limit(metrics, clock):
    for second in range(10):
        clock.at(second)
        metrics.record(float(second), 200)
        metrics.mark(users=second, stage=0)
    rows = metrics.timeline(limit=4)  # 10 seconds in groups of 3
    assert [r["t"] for r in rows] == [0, 3, 6, 9]
    assert [r["users"] for r in rows] == [2, 5, 8, 9]
    # three requests per group of three seconds; the last group holds one request but still spans three seconds
    assert [r["rps"] for r in rows] == [1.0, 1.0, 1.0, 0.3]
