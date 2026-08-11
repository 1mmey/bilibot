from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import types
from collections import deque
from pathlib import Path

from notifier import NotificationResult


def load_monitor_module():
    module_name = "monitor_topic_user_test"
    if module_name in sys.modules:
        return sys.modules[module_name]

    sys.modules.setdefault("config", types.ModuleType("config"))
    module_path = Path(__file__).resolve().parents[1] / "src" / "monitor-topic-user.py"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


class FakeArchive:
    def __init__(self):
        self.image_updates = []
        self.comment_updates = []
        self.sent = []
        self.failed = []
        self.disabled = []
        self.appended = []

    def update_notification_image_path(self, outbox_id: int, image_path: str) -> None:
        self.image_updates.append((outbox_id, image_path))

    def update_comment_screenshot_path(self, event_id: str, image_path: str) -> None:
        self.comment_updates.append((event_id, image_path))

    def mark_notification_sent(self, outbox_id: int, sent_at: str, message_id: int) -> None:
        self.sent.append((outbox_id, message_id))

    def mark_notification_failed(self, outbox_id: int, error: str, attempted_at: str) -> None:
        self.failed.append((outbox_id, error))

    def has_event(self, event_id: str) -> bool:
        return False

    def append_event(self, event) -> bool:
        self.appended.append(event)
        return True

    def mark_event_notification_disabled(self, event_table: str, event_id: str) -> None:
        self.disabled.append((event_table, event_id))


class FakeNotifier:
    def __init__(self):
        self.image_paths = []

    async def send(self, message: str, image_path=None) -> NotificationResult:
        self.image_paths.append(image_path)
        return NotificationResult(True, message_id=321, attempt="文字")


def test_missing_screenshot_falls_back_to_text_without_retry_backlog(tmp_path) -> None:
    module = load_monitor_module()
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.archive = FakeArchive()
    monitor.notifier = FakeNotifier()
    monitor.notification_semaphore = asyncio.Semaphore(1)
    monitor.active_notification_outbox_ids = set()
    monitor.pending_screenshot_outbox_ids = set()

    missing_image = tmp_path / "missing.png"
    record = {
        "outbox_id": 7,
        "event_table": "comment_events",
        "event_id": "event-7",
        "message": "hello",
        "image_path": str(missing_image),
    }

    asyncio.run(monitor._send_notification_record(record))

    assert monitor.notifier.image_paths == [None]
    assert monitor.archive.image_updates == [(7, "")]
    assert monitor.archive.comment_updates == [("event-7", "")]
    assert monitor.archive.sent == [(7, 321)]
    assert monitor.archive.failed == []


def test_recent_event_cache_is_bounded() -> None:
    module = load_monitor_module()
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.recent_event_cache_size = 2
    monitor.recent_event_ids = set()
    monitor.recent_event_order = deque()

    monitor._remember_event_id("one")
    monitor._remember_event_id("two")
    monitor._remember_event_id("three")

    assert monitor.recent_event_ids == {"two", "three"}
    assert list(monitor.recent_event_order) == ["two", "three"]


def test_onebot_disabled_archives_event_without_outbox_or_screenshot() -> None:
    module = load_monitor_module()
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.archive = FakeArchive()
    monitor.notifier = types.SimpleNamespace(enabled=False)
    monitor.recent_event_cache_size = 10
    monitor.recent_event_ids = set()
    monitor.recent_event_order = deque()
    monitor.total_found = 0

    event = {
        "event_id": "event-disabled",
        "event_type": "comment",
        "target_uid": 1,
        "dynamic_id": "2",
        "discovered_at": "2026-07-12 00:00:00",
        "content": "hello",
    }

    assert asyncio.run(monitor._handle_event(event)) is True
    assert monitor.archive.disabled == [("comment_events", "event-disabled")]
    assert monitor.total_found == 1


def test_screenshot_total_budget_remains_final_safety_limit() -> None:
    module = load_monitor_module()

    async def run() -> None:
        monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
        monitor.screenshot_total_timeout_seconds = 0.01
        reasons = []

        async def slow_capture(event):
            await asyncio.sleep(60)
            return Path("unused.png")

        async def render_fallback(event, reason):
            reasons.append(reason)
            return Path("fallback.png")

        monitor._maybe_capture_comment_screenshot = slow_capture
        monitor._render_comment_screenshot_fallback = render_fallback

        assert await monitor._capture_comment_screenshot_with_timeout({"event_id": "slow"}) == Path("fallback.png")
        assert reasons == ["total_timeout"]

    asyncio.run(run())


def test_monitor_passes_comment_api_data_to_fallback_renderer(tmp_path) -> None:
    module = load_monitor_module()

    async def run() -> None:
        monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
        monitor.screenshot_fallback_timeout_seconds = 1
        monitor._comment_screenshot_output_path = lambda event: tmp_path / "fallback.png"
        calls = []

        class FakePool:
            async def render_fallback(self, **kwargs):
                calls.append(kwargs)
                return kwargs["output_path"]

        monitor.screenshot_pool = FakePool()
        event = {
            "event_id": "fallback-event",
            "target_name": "星瞳_Official",
            "comment_text": "hello",
            "commented_at": "2026-07-20 01:02:03",
            "avatar_url": "https://i0.hdslb.com/avatar.png",
        }

        assert await monitor._render_comment_screenshot_fallback(event, "capture_failed") == tmp_path / "fallback.png"
        assert calls == [
            {
                "commenter_name": "星瞳_Official",
                "comment_text": "hello",
                "commented_at": "2026-07-20 01:02:03",
                "avatar_url": "https://i0.hdslb.com/avatar.png",
                "output_path": tmp_path / "fallback.png",
                "event_id": "fallback-event",
            }
        ]

    asyncio.run(run())


def test_monitor_passes_separate_queue_and_execution_timeouts(tmp_path, monkeypatch) -> None:
    module = load_monitor_module()

    async def run() -> None:
        monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
        monitor.comment_screenshot_enabled = True
        monitor.screenshot_retry_attempts = 1
        monitor.screenshot_retry_delay_seconds = 0
        monitor.screenshot_queue_timeout_seconds = 7
        monitor.screenshot_attempt_timeout_seconds = 23
        monitor._comment_screenshot_output_path = lambda event: tmp_path / "result.png"
        calls = []

        class FakePool:
            async def capture(self, **kwargs):
                calls.append(kwargs)
                return tmp_path / "result.png"

        monitor.screenshot_pool = FakePool()
        fake_credential = tmp_path / "credential.json"
        fake_credential.write_text('{"cookies":{"SESSDATA":"test"}}', encoding="utf-8")
        monkeypatch.setattr(module, "first_credential_file", lambda path: fake_credential)
        monkeypatch.setattr(module.config, "CREDENTIALS_DIR", tmp_path, raising=False)
        monkeypatch.setattr(module.config, "SCREENSHOT_TIMEOUT_MS", 20000, raising=False)

        event = {
            "event_id": "event-timeouts",
            "event_type": "comment",
            "dynamic_url": "https://t.bilibili.com/1",
            "content": "hello",
            "raw": {"rpid": "2"},
            "comment_level": "root",
        }
        assert await monitor._maybe_capture_comment_screenshot(event) == tmp_path / "result.png"
        assert calls[0]["queue_timeout_seconds"] == 7
        assert calls[0]["execution_timeout_seconds"] == 23
        assert calls[0]["root_comment_id"] == ""

    asyncio.run(run())


def test_stop_request_interrupts_wait_and_drains_background_tasks() -> None:
    module = load_monitor_module()

    async def run() -> None:
        monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
        monitor.stop_event = asyncio.Event()
        monitor.shutdown_drain_timeout_seconds = 1.0
        completed = []

        async def background_task() -> None:
            await asyncio.sleep(0)
            completed.append(True)

        monitor.notification_tasks = {asyncio.create_task(background_task())}
        asyncio.get_running_loop().call_soon(monitor.request_stop, "TEST")

        assert await monitor._wait_for_stop(60) is True
        await monitor._drain_notification_tasks()
        assert completed == [True]

    asyncio.run(run())


def test_dynamic_scan_failure_logs_dynamic_id_and_stage(caplog) -> None:
    module = load_monitor_module()
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.check_workers = 1
    monitor.total_checks = 42

    async def fail_scan(index, total, dyn_item, worker_id):
        error = RuntimeError("probe failed")
        module._tag_scan_exception(error, "comment")
        raise error

    monitor._scan_dynamic = fail_scan
    caplog.set_level(logging.WARNING)

    result = asyncio.run(monitor._scan_dynamics([(7, {"id_str": "123456789012345678"})]))

    assert result == (0, 0, None)
    assert "round=42" in caplog.text
    assert "depth=7" in caplog.text
    assert "batch=1" in caplog.text
    assert "dyn=123456789012.." in caplog.text
    assert "stage=comment" in caplog.text


def make_continuous_queue_monitor(module):
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.scan_queue = asyncio.PriorityQueue()
    monitor.scan_pending_ids = set()
    monitor.scan_latest_items = {}
    monitor.scan_last_completed_at = {}
    monitor.scan_batches = {}
    monitor.scan_sequence = 0
    monitor.scan_batch_sequence = 0
    monitor.total_checks = 1
    monitor.check_interval = 5
    monitor.dynamic_hot_size = 20
    monitor.dynamic_patrol_deadline_seconds = 60
    return monitor


def test_continuous_queue_prioritizes_hot_items_and_deduplicates(monkeypatch) -> None:
    module = load_monitor_module()
    monitor = make_continuous_queue_monitor(module)
    monkeypatch.setattr(module.time, "monotonic", lambda: 100.0)
    hot = {"id_str": "hot"}
    patrol = {"id_str": "patrol"}

    assert monitor._enqueue_scan_candidates(
        [(21, patrol), (1, hot)],
        [hot, patrol],
        mode="normal",
        was_active=False,
    ) == 2
    assert monitor._enqueue_scan_candidates(
        [(1, {"id_str": "hot"})],
        [hot, patrol],
        mode="normal",
        was_active=False,
    ) == 0

    first = monitor.scan_queue.get_nowait()
    second = monitor.scan_queue.get_nowait()
    assert first[5] == "hot"
    assert second[5] == "patrol"
    assert first[0] == 100.0
    assert second[0] == 160.0
    monitor.scan_queue.task_done()
    monitor.scan_queue.task_done()


def test_continuous_queue_promotes_overdue_patrol_ahead_of_newer_hot_work(monkeypatch) -> None:
    module = load_monitor_module()
    monitor = make_continuous_queue_monitor(module)
    monitor.scan_last_completed_at = {"hot": 99.0, "patrol": 30.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: 100.0)
    hot = {"id_str": "hot"}
    patrol = {"id_str": "patrol"}

    monitor._enqueue_scan_candidates(
        [(1, hot), (21, patrol)],
        [hot, patrol],
        mode="normal",
        was_active=False,
    )

    first = monitor.scan_queue.get_nowait()
    second = monitor.scan_queue.get_nowait()
    assert first[5] == "patrol"
    assert first[0] == 90.0
    assert second[5] == "hot"
    assert second[0] == 104.0
    monitor.scan_queue.task_done()
    monitor.scan_queue.task_done()


def test_continuous_worker_finishes_batch_without_round_barrier() -> None:
    module = load_monitor_module()

    async def run() -> None:
        monitor = make_continuous_queue_monitor(module)
        monitor.scan_resume_event = asyncio.Event()
        monitor.scan_resume_event.set()
        monitor.scan_risk_error = None
        monitor.request_delay = 0
        monitor.dynamic_active_last_hit_at = 0

        async def scan_dynamic(depth, total, dyn_item, worker_id):
            return 0, 0, False

        monitor._scan_dynamic = scan_dynamic
        monitor._enqueue_scan_candidates(
            [(1, {"id_str": "one"})],
            [{"id_str": "one"}],
            mode="normal",
            was_active=False,
        )
        worker = asyncio.create_task(monitor._continuous_scan_worker(1))
        await asyncio.wait_for(monitor.scan_queue.join(), timeout=1)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

        assert monitor.scan_pending_ids == set()
        assert monitor.scan_batches == {}
        assert "one" in monitor.scan_last_completed_at

    asyncio.run(run())


def test_continuous_worker_skips_request_delay_after_final_task(monkeypatch) -> None:
    module = load_monitor_module()
    real_sleep = asyncio.sleep
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(module.asyncio, "sleep", fake_sleep)

    async def run() -> None:
        monitor = make_continuous_queue_monitor(module)
        monitor.scan_resume_event = asyncio.Event()
        monitor.scan_resume_event.set()
        monitor.scan_risk_error = None
        monitor.request_delay = 0.5

        async def scan_dynamic(depth, total, dyn_item, worker_id):
            return 0, 0, True

        monitor._scan_dynamic = scan_dynamic
        monitor._enqueue_scan_candidates(
            [(1, {"id_str": "one"})],
            [{"id_str": "one"}],
            mode="normal",
            was_active=False,
        )
        worker = asyncio.create_task(monitor._continuous_scan_worker(1))
        await asyncio.wait_for(monitor.scan_queue.join(), timeout=1)
        await real_sleep(0)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(run())
    assert sleeps == []


def test_non_risk_response_error_only_fails_current_dynamic() -> None:
    module = load_monitor_module()

    async def run() -> None:
        monitor = make_continuous_queue_monitor(module)
        monitor.scan_resume_event = asyncio.Event()
        monitor.scan_resume_event.set()
        monitor.scan_risk_error = None
        monitor.request_delay = 0
        processed = []

        async def scan_dynamic(depth, total, dyn_item, worker_id):
            dyn_id = dyn_item["id_str"]
            processed.append(dyn_id)
            if dyn_id == "bad":
                raise module.ResponseCodeException(4101128, "请求数据发生错误")
            return 0, 0, False

        monitor._scan_dynamic = scan_dynamic
        items = [{"id_str": "bad"}, {"id_str": "good"}]
        monitor._enqueue_scan_candidates(
            list(enumerate(items, start=1)),
            items,
            mode="normal",
            was_active=False,
        )
        worker = asyncio.create_task(monitor._continuous_scan_worker(1))
        await asyncio.wait_for(monitor.scan_queue.join(), timeout=1)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

        assert processed == ["bad", "good"]
        assert monitor.scan_risk_error is None
        assert monitor.scan_resume_event.is_set()
        assert set(monitor.scan_last_completed_at) == {"bad", "good"}
        assert monitor.scan_batches == {}

    asyncio.run(run())


def test_risk_response_error_still_pauses_continuous_queue() -> None:
    module = load_monitor_module()

    async def run() -> None:
        monitor = make_continuous_queue_monitor(module)
        monitor.scan_resume_event = asyncio.Event()
        monitor.scan_resume_event.set()
        monitor.scan_risk_error = None
        monitor.request_delay = 0

        async def scan_dynamic(depth, total, dyn_item, worker_id):
            raise module.ResponseCodeException(-352, "captcha risk control")

        monitor._scan_dynamic = scan_dynamic
        item = {"id_str": "risk"}
        monitor._enqueue_scan_candidates(
            [(1, item)],
            [item],
            mode="normal",
            was_active=False,
        )
        worker = asyncio.create_task(monitor._continuous_scan_worker(1))
        await asyncio.wait_for(monitor.scan_queue.join(), timeout=1)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

        assert isinstance(monitor.scan_risk_error, module.ResponseCodeException)
        assert not monitor.scan_resume_event.is_set()
        assert "risk" not in monitor.scan_last_completed_at

    asyncio.run(run())


def test_round_interval_is_measured_from_round_start(monkeypatch) -> None:
    module = load_monitor_module()
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.comment_screenshot_enabled = False
    monitor.stop_event = asyncio.Event()
    monitor.check_interval = 5
    monitor.scan_risk_error = None
    monitor.scan_resume_event = asyncio.Event()
    monitor.scan_resume_event.set()
    monitor.scan_queue = types.SimpleNamespace(qsize=lambda: 0)
    waits = []

    class FakePool:
        async def close(self):
            return None

    async def run_once():
        return None

    async def wait_for_stop(seconds):
        waits.append(seconds)
        return True

    async def no_op():
        return None

    monitor.screenshot_pool = FakePool()
    monitor.run_once = run_once
    monitor._wait_for_stop = wait_for_stop
    monitor._stop_scan_workers = no_op
    monitor._drain_notification_tasks = no_op
    monitor._start_scan_workers = lambda: None
    monitor._log_startup = lambda: None
    clock = iter([100.0, 103.0])
    monkeypatch.setattr(module, "time", types.SimpleNamespace(monotonic=lambda: next(clock)))

    asyncio.run(monitor.run_forever())
    assert waits == [2.0]


def test_dynamic_events_are_handled_as_each_probe_stage_finishes() -> None:
    module = load_monitor_module()
    monitor = module.TopicUserMonitor.__new__(module.TopicUserMonitor)
    monitor.max_reaction_pages = 1
    monitor.max_comment_pages = 1
    monitor.max_sub_comment_pages = 1
    monitor.sub_comment_page_size = 10
    monitor.request_delay = 0
    monitor.target_uids = [1]
    monitor.cred_manager = types.SimpleNamespace(get_credential=lambda: (object(), "test"))
    handled = []

    class FakeClient:
        async def find_target_reactions(self, **kwargs):
            assert handled == ["publish"]
            return [{"event_type": "like"}], {}

        async def find_target_comments(self, **kwargs):
            assert handled == ["publish", "like"]
            return [{"event_type": "comment"}], {}

    async def handle_event(event):
        handled.append(event["event_type"])
        return True

    monitor.client = FakeClient()
    monitor._handle_event = handle_event
    monitor._build_publish_events = lambda context: [{"event_type": "publish"}]
    monitor._build_reaction_event = lambda context, event: dict(event)
    monitor._build_comment_event = lambda context, event: dict(event)

    dyn_item = {
        "id_str": "1",
        "modules": {
            "module_author": {},
            "module_dynamic": {},
            "module_stat": {
                "like": {"count": 1},
                "forward": {"count": 0},
                "comment": {"count": 1},
            },
        },
    }

    result = asyncio.run(monitor._scan_dynamic(1, 1, dyn_item, 1))
    assert result == (3, 3, True)
    assert handled == ["publish", "like", "comment"]


def test_partial_discovery_still_triggers_pursuit_when_later_stage_fails() -> None:
    module = load_monitor_module()

    async def run() -> None:
        monitor = make_continuous_queue_monitor(module)
        monitor.scan_resume_event = asyncio.Event()
        monitor.scan_resume_event.set()
        monitor.scan_risk_error = None
        monitor.request_delay = 0
        monitor.max_reaction_pages = 1
        monitor.max_comment_pages = 1
        monitor.max_sub_comment_pages = 1
        monitor.sub_comment_page_size = 10
        monitor.target_uids = [1]
        monitor.cred_manager = types.SimpleNamespace(get_credential=lambda: (object(), "test"))
        handled = []
        hits = []

        class FakeClient:
            async def find_target_reactions(self, **kwargs):
                return [{"event_type": "like"}], {}

            async def find_target_comments(self, **kwargs):
                raise RuntimeError("comment probe failed")

        async def handle_event(event):
            handled.append(event["event_type"])
            return True

        monitor.client = FakeClient()
        monitor._handle_event = handle_event
        monitor._build_publish_events = lambda context: [{"event_type": "publish"}]
        monitor._build_reaction_event = lambda context, event: dict(event)
        monitor._build_comment_event = lambda context, event: dict(event)
        monitor._record_dynamic_hit = lambda dynamics, depth, was_active: hits.append(
            (depth, was_active)
        )

        dyn_item = {
            "id_str": "one",
            "modules": {
                "module_author": {},
                "module_dynamic": {},
                "module_stat": {
                    "like": {"count": 1},
                    "forward": {"count": 0},
                    "comment": {"count": 1},
                },
            },
        }
        monitor._enqueue_scan_candidates(
            [(1, dyn_item)],
            [dyn_item],
            mode="normal",
            was_active=False,
        )

        worker = asyncio.create_task(monitor._continuous_scan_worker(1))
        await asyncio.wait_for(monitor.scan_queue.join(), timeout=1)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

        assert handled == ["publish", "like"]
        assert hits == [(1, False)]
        assert monitor.scan_batches == {}

    asyncio.run(run())
