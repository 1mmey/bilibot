from __future__ import annotations

import time

from test_monitor_recovery import load_monitor_module


def make_dynamic(index: int, age_minutes: float = 10) -> dict:
    return {
        "id_str": str(index),
        "modules": {
            "module_author": {"pub_ts": time.time() - age_minutes * 60},
        },
    }


def make_monitor():
    module = load_monitor_module()
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.dynamic_hot_size = 3
    monitor.dynamic_patrol_size = 2
    monitor.dynamic_patrol_overlap = 1
    monitor.dynamic_active_size = 4
    monitor.dynamic_active_overlap = 1
    monitor.dynamic_active_timeout_seconds = 30 * 60
    monitor.dynamic_sentinel_size = 2
    monitor.dynamic_sentinel_interval_seconds = 60
    monitor.dynamic_max_age_minutes = 24 * 60
    monitor.dynamic_feed_limit_max = 100
    monitor.dynamic_fetch_margin = 2
    monitor.dynamic_patrol_anchor_id = ""
    monitor.dynamic_patrol_anchor_depth = 4
    monitor.dynamic_active_anchor_id = ""
    monitor.dynamic_active_anchor_depth = 1
    monitor.dynamic_active_last_hit_at = 0.0
    monitor.dynamic_active_last_sentinel_at = 0.0
    monitor.dynamic_active_exhausted = False
    return monitor


def depths(candidates) -> list[int]:
    return [depth for depth, _ in candidates]


def test_normal_window_keeps_hot_and_advances_patrol_after_commit() -> None:
    monitor = make_monitor()
    dynamics = [make_dynamic(index) for index in range(1, 9)]

    candidates, selection = monitor._select_normal_candidates(dynamics, requested_limit=8)

    assert depths(candidates) == [1, 2, 3, 4, 5]
    assert monitor.dynamic_patrol_anchor_id == ""
    assert selection["next_anchor_id"] == "5"
    assert selection["next_anchor_depth"] == 5

    monitor._commit_dynamic_selection(selection, now=100)
    candidates, selection = monitor._select_normal_candidates(dynamics, requested_limit=8)

    assert depths(candidates) == [1, 2, 3, 5, 6]
    assert selection["next_anchor_id"] == "6"


def test_active_window_stays_near_last_hit_and_adds_due_sentinel() -> None:
    monitor = make_monitor()
    dynamics = [make_dynamic(index) for index in range(1, 11)]
    monitor.dynamic_active_anchor_id = "3"
    monitor.dynamic_active_anchor_depth = 3
    monitor.dynamic_active_last_sentinel_at = 100

    candidates, selection = monitor._select_active_candidates(dynamics, requested_limit=10, now=120)
    assert depths(candidates) == [3, 4, 5, 6]
    assert selection["sentinel"] == 0
    assert selection["next_anchor_id"] == "3"

    monitor._commit_dynamic_selection(selection, now=120)
    candidates, selection = monitor._select_active_candidates(dynamics, requested_limit=10, now=161)

    assert depths(candidates) == [1, 2, 3, 4, 5, 6]
    assert selection["sentinel"] == 2
    assert selection["pursuit"] == 4


def test_active_hit_moves_window_to_deeper_interaction(monkeypatch) -> None:
    module = load_monitor_module()
    monitor = make_monitor()
    dynamics = [make_dynamic(index) for index in range(1, 11)]
    monitor.dynamic_active_anchor_id = "3"
    monitor.dynamic_active_anchor_depth = 3
    monitor.dynamic_active_last_hit_at = 100
    monkeypatch.setattr(module.time, "time", lambda: 200.0)

    monitor._record_dynamic_hit(dynamics, deepest_new_depth=7, was_active=True)

    assert monitor.dynamic_active_anchor_id == "6"
    assert monitor.dynamic_active_anchor_depth == 6
    assert monitor.dynamic_active_last_hit_at == 200.0


def test_active_boundary_keeps_old_patrol_fallback() -> None:
    monitor = make_monitor()
    dynamics = [make_dynamic(index) for index in range(1, 21)]
    monitor.dynamic_active_exhausted = True
    monitor.dynamic_patrol_anchor_depth = 4
    monitor.dynamic_active_last_sentinel_at = 100

    assert monitor._dynamic_fetch_limit(True) > monitor.dynamic_sentinel_size
    candidates, selection = monitor._select_active_candidates(dynamics, requested_limit=20, now=200)

    assert selection["sentinel"] == 2
    assert selection["patrol"] == 2
    assert depths(candidates) == [1, 2, 4, 5]

    monitor._commit_dynamic_selection(selection, now=200)
    assert monitor.dynamic_patrol_anchor_depth == 5


def test_hit_starts_pursuit_near_deepest_new_dynamic(monkeypatch) -> None:
    module = load_monitor_module()
    monitor = make_monitor()
    dynamics = [make_dynamic(index) for index in range(1, 11)]
    monkeypatch.setattr(module.time, "time", lambda: 5000.0)

    monitor._record_dynamic_hit(dynamics, deepest_new_depth=8, was_active=False)

    assert monitor.dynamic_active_last_hit_at == 5000.0
    assert monitor.dynamic_active_anchor_id == "7"
    assert monitor.dynamic_active_anchor_depth == 7
    assert not monitor.dynamic_active_exhausted


def test_session_timeout_returns_to_normal_mode() -> None:
    monitor = make_monitor()
    monitor.dynamic_active_last_hit_at = 1000
    monitor.dynamic_active_anchor_id = "50"
    monitor.dynamic_active_anchor_depth = 50
    monitor.dynamic_active_exhausted = True

    assert monitor._dynamic_active(1000 + 29 * 60)
    assert not monitor._dynamic_active(1000 + 31 * 60)
    assert monitor.dynamic_active_anchor_id == ""
    assert monitor.dynamic_active_anchor_depth == 1
    assert not monitor.dynamic_active_exhausted


def test_window_stops_before_dynamic_older_than_max_age() -> None:
    module = load_monitor_module()
    dynamics = [make_dynamic(1, 30), make_dynamic(2, 60), make_dynamic(3, 1500)]

    selected = module._take_dynamic_range(dynamics, start=0, count=3, max_age_minutes=1440)

    assert depths(selected) == [1, 2]
    assert module._range_reached_boundary(
        dynamics,
        start=0,
        selected_count=2,
        requested_count=3,
        fetched_limit=3,
        max_age_minutes=1440,
    )


def test_risk_detection_includes_observed_minus_352_code() -> None:
    module = load_monitor_module()
    assert module._is_risk_exception(RuntimeError("ResponseCodeException: 访问异常 (-352)"))
