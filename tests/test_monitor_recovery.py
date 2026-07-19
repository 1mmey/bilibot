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
