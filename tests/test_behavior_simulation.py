from __future__ import annotations

from dataclasses import dataclass

from test_monitor_recovery import load_monitor_module


@dataclass(frozen=True)
class SimulatedInteraction:
    name: str
    occurred_at: int
    depth: int


@dataclass
class SimulationResult:
    detected_at: dict[str, int]
    modes: list[str]
    scanned_depths: list[list[int]]

    def latency(self, interaction: SimulatedInteraction) -> int:
        return self.detected_at[interaction.name] - interaction.occurred_at


def make_behavior_monitor():
    module = load_monitor_module()
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.dynamic_hot_size = 20
    monitor.dynamic_patrol_size = 10
    monitor.dynamic_patrol_overlap = 2
    monitor.dynamic_active_size = 30
    monitor.dynamic_active_overlap = 5
    monitor.dynamic_active_timeout_seconds = 30 * 60
    monitor.dynamic_sentinel_size = 5
    monitor.dynamic_sentinel_interval_seconds = 60
    monitor.dynamic_max_age_minutes = 24 * 60
    monitor.dynamic_feed_limit_max = 240
    monitor.dynamic_fetch_margin = 20
    monitor.dynamic_patrol_anchor_id = ""
    monitor.dynamic_patrol_anchor_depth = 21
    monitor.dynamic_active_anchor_id = ""
    monitor.dynamic_active_anchor_depth = 1
    monitor.dynamic_active_last_hit_at = 0.0
    monitor.dynamic_active_last_sentinel_at = 0.0
    monitor.dynamic_active_exhausted = False
    return monitor


def make_feed(base_time: float, count: int = 180) -> list[dict]:
    return [
        {
            "id_str": str(depth),
            "modules": {
                "module_author": {"pub_ts": base_time - depth * 5 * 60},
            },
        }
        for depth in range(1, count + 1)
    ]


def simulate_behavior(
    monkeypatch,
    interactions: list[SimulatedInteraction],
    duration_seconds: int,
    round_seconds: int = 20,
    scan_seconds: int = 15,
) -> SimulationResult:
    module = load_monitor_module()
    monitor = make_behavior_monitor()
    base_time = 2_000_000_000.0
    clock = [base_time]
    monkeypatch.setattr(module.time, "time", lambda: clock[0])
    feed = make_feed(base_time)
    detected_at: dict[str, int] = {}
    modes: list[str] = []
    scanned_depths: list[list[int]] = []

    for round_started_at in range(0, duration_seconds + 1, round_seconds):
        clock[0] = base_time + round_started_at
        active_mode = monitor._dynamic_active(clock[0])
        requested_limit = monitor._dynamic_fetch_limit(active_mode)
        fetched = feed[:requested_limit]
        candidates, selection = monitor._select_dynamic_candidates(
            fetched,
            requested_limit=requested_limit,
            active_mode=active_mode,
            now=clock[0],
        )
        candidate_depths = {depth for depth, _ in candidates}
        newly_detected = [
            interaction
            for interaction in interactions
            if interaction.name not in detected_at
            and interaction.occurred_at <= round_started_at
            and interaction.depth in candidate_depths
        ]

        monitor._commit_dynamic_selection(selection, clock[0])
        if newly_detected:
            detected_time = round_started_at + scan_seconds
            for interaction in newly_detected:
                detected_at[interaction.name] = detected_time
            clock[0] = base_time + detected_time
            monitor._record_dynamic_hit(
                fetched,
                deepest_new_depth=max(interaction.depth for interaction in newly_detected),
                was_active=active_mode,
            )

        modes.append(str(selection["mode"]))
        scanned_depths.append(sorted(candidate_depths))

    return SimulationResult(detected_at, modes, scanned_depths)


def test_occasional_interactions_are_found_by_hot_area_or_patrol(monkeypatch) -> None:
    interactions = [
        SimulatedInteraction("recent-single", occurred_at=5, depth=7),
        SimulatedInteraction("old-single", occurred_at=45 * 60, depth=65),
        SimulatedInteraction("recent-again", occurred_at=90 * 60, depth=12),
    ]

    result = simulate_behavior(monkeypatch, interactions, duration_seconds=100 * 60)

    assert set(result.detected_at) == {interaction.name for interaction in interactions}
    latencies = [result.latency(interaction) for interaction in interactions]
    assert latencies[0] <= 35
    assert latencies[1] <= 8 * 60
    assert latencies[2] <= 35
    assert sum(latencies) / len(latencies) <= 3 * 60
    assert "active" in result.modes


def test_large_session_follows_user_from_recent_to_old_without_missing(monkeypatch) -> None:
    interactions = [
        SimulatedInteraction("batch-01", occurred_at=0, depth=8),
        SimulatedInteraction("batch-02", occurred_at=60, depth=22),
        SimulatedInteraction("batch-03", occurred_at=120, depth=38),
        SimulatedInteraction("batch-04", occurred_at=210, depth=55),
        SimulatedInteraction("batch-05", occurred_at=330, depth=76),
        SimulatedInteraction("batch-06", occurred_at=480, depth=98),
        SimulatedInteraction("batch-07", occurred_at=630, depth=121),
        SimulatedInteraction("batch-08", occurred_at=780, depth=145),
        SimulatedInteraction("batch-09", occurred_at=900, depth=165),
    ]

    result = simulate_behavior(monkeypatch, interactions, duration_seconds=20 * 60)

    assert set(result.detected_at) == {interaction.name for interaction in interactions}
    latencies = sorted(result.latency(interaction) for interaction in interactions)
    assert sum(latencies) / len(latencies) <= 25
    assert latencies[round((len(latencies) - 1) * 0.95)] <= 35
    assert max(latencies) <= 60
    assert result.modes.count("active") >= 40
