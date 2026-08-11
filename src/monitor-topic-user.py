from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import signal
import time
from collections import deque
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from bilibili_api.exceptions import ResponseCodeException

import config
from activity_archive import ActivityArchive, event_table_for
from bili_client import BiliTopicClient
from credential_manager import CredentialManager
from notifier import OneBotNotifier
from screenshot_dynamic import CommentScreenshotBrowserPool, first_credential_file, screenshot_path_for_event
from time_utils import format_china_datetime, format_china_timestamp, now_china_time


logger = logging.getLogger(__name__)

EVENT_LABELS = {
    "publish": "发布话题动态",
    "like": "点赞",
    "repost": "转发",
    "comment": "评论",
}


@dataclass
class _ContinuousScanBatch:
    check_number: int
    mode: str
    dynamics: list[dict[str, Any]]
    was_active: bool
    selected_count: int
    enqueued_count: int
    started_at: float
    pending_count: int = 0
    candidate_event_count: int = 0
    new_event_count: int = 0
    deepest_new_depth: int | None = None
    failed_count: int = 0


class TopicUserMonitor:
    def __init__(self):
        self.topic_id = int(config.TOPIC_ID)
        self.target_uids = [int(uid) for uid in config.TARGET_UIDS]
        self.check_interval = int(config.CHECK_INTERVAL)
        self.request_delay = float(config.REQUEST_DELAY)
        self.dynamic_hot_size = max(1, int(getattr(config, "DYNAMIC_HOT_SIZE", 20)))
        self.dynamic_patrol_size = max(1, int(getattr(config, "DYNAMIC_PATROL_SIZE", 10)))
        self.dynamic_patrol_overlap = min(
            self.dynamic_patrol_size - 1,
            max(0, int(getattr(config, "DYNAMIC_PATROL_OVERLAP", 1))),
        )
        self.dynamic_active_size = max(1, int(getattr(config, "DYNAMIC_ACTIVE_SIZE", 30)))
        self.dynamic_active_overlap = min(
            self.dynamic_active_size - 1,
            max(0, int(getattr(config, "DYNAMIC_ACTIVE_OVERLAP", 5))),
        )
        self.dynamic_active_timeout_seconds = max(
            60.0,
            float(getattr(config, "DYNAMIC_ACTIVE_TIMEOUT_SECONDS", 30 * 60)),
        )
        self.dynamic_sentinel_size = max(0, int(getattr(config, "DYNAMIC_SENTINEL_SIZE", 5)))
        self.dynamic_sentinel_interval_seconds = max(
            1.0,
            float(getattr(config, "DYNAMIC_SENTINEL_INTERVAL_SECONDS", 60)),
        )
        self.dynamic_max_age_minutes = max(
            60.0,
            float(getattr(config, "DYNAMIC_MAX_AGE_HOURS", 24)) * 60,
        )
        self.dynamic_feed_limit_max = max(
            self.dynamic_hot_size + self.dynamic_patrol_size,
            int(getattr(config, "DYNAMIC_FEED_LIMIT_MAX", 240)),
        )
        self.dynamic_fetch_margin = max(0, int(getattr(config, "DYNAMIC_FETCH_MARGIN", 20)))
        self.dynamic_page_delay = max(0.0, float(getattr(config, "DYNAMIC_PAGE_DELAY", min(self.request_delay, 0.3))))
        self.check_workers = max(1, int(getattr(config, "DYNAMIC_SCAN_WORKERS", 5)))
        self.dynamic_patrol_deadline_seconds = max(
            float(self.check_interval),
            float(getattr(config, "DYNAMIC_PATROL_DEADLINE_SECONDS", 60)),
        )
        self.dynamic_patrol_anchor_id = ""
        self.dynamic_patrol_anchor_depth = self.dynamic_hot_size + 1
        self.dynamic_active_anchor_id = ""
        self.dynamic_active_anchor_depth = 1
        self.dynamic_active_last_hit_at = 0.0
        self.dynamic_active_last_sentinel_at = 0.0
        self.dynamic_active_exhausted = False
        self.max_reaction_pages = int(getattr(config, "MAX_REACTION_PAGES", 1))
        self.max_comment_pages = int(getattr(config, "MAX_COMMENT_PAGES", 1))
        self.max_sub_comment_pages = int(getattr(config, "MAX_SUB_COMMENT_PAGES", 1))
        self.sub_comment_page_size = int(getattr(config, "SUB_COMMENT_PAGE_SIZE", 10))

        self.cred_manager = CredentialManager(
            config.CREDENTIALS_DIR,
            use_multi_credential=bool(config.USE_MULTI_CREDENTIAL),
        )
        self.client = BiliTopicClient(
            comment_meta_cache_size=int(getattr(config, "COMMENT_META_CACHE_SIZE", 2000)),
        )
        archive_db_file = Path(getattr(config, "ACTIVITY_DB_FILE", config.PROJECT_ROOT / "data" / "activity_events.sqlite3"))
        self.archive = ActivityArchive(archive_db_file)
        self.recent_event_cache_size = max(0, int(getattr(config, "RECENT_EVENT_CACHE_SIZE", 5000)))
        self.recent_event_ids: set[str] = set()
        self.recent_event_order: deque[str] = deque()
        self.onebot_timeout_seconds = max(1, int(getattr(config, "ONEBOT_TIMEOUT_SECONDS", 20)))
        self.notifier = OneBotNotifier(
            enabled=bool(config.ENABLE_ONEBOT),
            http_url=str(config.ONEBOT_HTTP_URL),
            target_type=str(config.ONEBOT_TARGET_TYPE),
            target_id=int(config.ONEBOT_TARGET_ID),
            access_token=str(getattr(config, "ONEBOT_ACCESS_TOKEN", "")),
            timeout=self.onebot_timeout_seconds,
        )
        self.comment_screenshot_enabled = bool(getattr(config, "ENABLE_COMMENT_SCREENSHOT", True))
        self.screenshot_workers = max(1, int(getattr(config, "SCREENSHOT_WORKERS", 2)))
        self.screenshot_retry_attempts = max(1, int(getattr(config, "SCREENSHOT_RETRY_ATTEMPTS", 2)))
        self.screenshot_retry_delay_seconds = max(0.0, float(getattr(config, "SCREENSHOT_RETRY_DELAY_SECONDS", 5)))
        self.screenshot_queue_timeout_seconds = max(
            0.1,
            float(getattr(config, "SCREENSHOT_QUEUE_TIMEOUT_SECONDS", 15)),
        )
        self.screenshot_attempt_timeout_seconds = max(
            1.0,
            float(getattr(config, "SCREENSHOT_ATTEMPT_TIMEOUT_SECONDS", 45)),
        )
        self.screenshot_total_timeout_seconds = max(
            1.0,
            float(getattr(config, "SCREENSHOT_TOTAL_TIMEOUT_SECONDS", 135)),
        )
        self.screenshot_fallback_timeout_seconds = max(
            1.0,
            float(getattr(config, "SCREENSHOT_FALLBACK_TIMEOUT_SECONDS", 8)),
        )
        self.notification_retry_limit = int(getattr(config, "NOTIFICATION_RETRY_LIMIT_PER_ROUND", 5))
        self.screenshot_pool = CommentScreenshotBrowserPool(
            workers=self.screenshot_workers,
            viewport_width=int(getattr(config, "SCREENSHOT_VIEWPORT_WIDTH", 1000)),
            viewport_height=int(getattr(config, "SCREENSHOT_VIEWPORT_HEIGHT", 1400)),
            device_scale_factor=int(getattr(config, "SCREENSHOT_DEVICE_SCALE_FACTOR", 2)),
            block_media=bool(getattr(config, "SCREENSHOT_BLOCK_MEDIA", True)),
            page_recycle_after=int(getattr(config, "SCREENSHOT_PAGE_RECYCLE_AFTER", 50)),
        )
        self.notification_semaphore = asyncio.Semaphore(max(1, int(getattr(config, "NOTIFICATION_WORKERS", 3))))
        self.notification_tasks: set[asyncio.Task[None]] = set()
        self.active_notification_outbox_ids: set[int] = set()
        self.pending_screenshot_outbox_ids: set[int] = set()
        self.stop_event = asyncio.Event()
        self.scan_queue: asyncio.PriorityQueue[
            tuple[float, int, int, int, int, str, dict[str, Any]]
        ] = asyncio.PriorityQueue()
        self.scan_worker_tasks: set[asyncio.Task[None]] = set()
        self.scan_pending_ids: set[str] = set()
        self.scan_latest_items: dict[str, dict[str, Any]] = {}
        self.scan_last_completed_at: dict[str, float] = {}
        self.scan_batches: dict[int, _ContinuousScanBatch] = {}
        self.scan_sequence = 0
        self.scan_batch_sequence = 0
        self.scan_risk_error: Exception | None = None
        self.scan_resume_event = asyncio.Event()
        self.scan_resume_event.set()
        self.shutdown_drain_timeout_seconds = max(
            0.0,
            float(getattr(config, "SHUTDOWN_DRAIN_TIMEOUT_SECONDS", 30)),
        )

        self.total_checks = 0
        self.total_found = 0

    async def run_forever(self) -> None:
        self._log_startup()
        if self.comment_screenshot_enabled:
            try:
                await self.screenshot_pool.start()
            except Exception as exc:
                logger.warning("评论截图浏览器池预热失败，将在首个任务时重试: %s", exc, exc_info=True)
        self._start_scan_workers()
        try:
            while not self.stop_event.is_set():
                round_started = time.monotonic()
                risk_pause = False
                try:
                    if self.scan_risk_error is not None:
                        raise self.scan_risk_error
                    await self.run_once()
                    if self.scan_risk_error is not None:
                        raise self.scan_risk_error
                except ResponseCodeException as exc:
                    logger.error("API 错误: %s", exc)
                    if _is_risk_exception(exc):
                        warning = f"[B站监控] 风控警告\n触发接口风险信号，暂停 5 分钟。\n错误: {exc}"
                        logger.warning("触发接口风险信号，暂停 5 分钟")
                        await self.notifier.send(warning)
                        risk_pause = True
                except Exception as exc:
                    logger.error("未预期错误: %s", exc, exc_info=True)
                    if _is_risk_exception(exc):
                        warning = f"[B站监控] 风控警告\n触发接口风险信号，暂停 5 分钟。\n错误: {exc}"
                        logger.warning("未预期错误包含风险信号，暂停 5 分钟")
                        await self.notifier.send(warning)
                        risk_pause = True

                if risk_pause:
                    self.scan_resume_event.clear()
                    if await self._wait_for_stop(300):
                        break
                    self.scan_risk_error = None
                    self.scan_resume_event.set()
                    continue
                if self.stop_event.is_set():
                    break
                round_elapsed = time.monotonic() - round_started
                wait_seconds = max(0.0, self.check_interval - round_elapsed)
                logger.debug(
                    "按目标轮次周期等待 %.2f 秒: target=%ss elapsed=%.2fs queue=%s",
                    wait_seconds,
                    self.check_interval,
                    round_elapsed,
                    self.scan_queue.qsize(),
                )
                if await self._wait_for_stop(wait_seconds):
                    break
        finally:
            await self._stop_scan_workers()
            await self._drain_notification_tasks()
            await self.screenshot_pool.close()

    def request_stop(self, signal_name: str = "") -> None:
        if self.stop_event.is_set():
            return
        logger.info("收到停止请求%s，当前轮结束后退出", f" ({signal_name})" if signal_name else "")
        self.stop_event.set()

    async def _wait_for_stop(self, seconds: float) -> bool:
        if self.stop_event.is_set():
            return True
        if seconds <= 0:
            return False
        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            return False
        return True

    def _start_scan_workers(self) -> None:
        if self.scan_worker_tasks:
            return
        for worker_id in range(1, self.check_workers + 1):
            task = asyncio.create_task(self._continuous_scan_worker(worker_id))
            self.scan_worker_tasks.add(task)
            task.add_done_callback(self.scan_worker_tasks.discard)
        logger.info("持续动态深查 worker 已启动: workers=%s", self.check_workers)

    async def _stop_scan_workers(self) -> None:
        tasks = [task for task in self.scan_worker_tasks if not task.done()]
        if not tasks:
            return
        if self.shutdown_drain_timeout_seconds > 0 and not self.scan_resume_event.is_set():
            self.scan_resume_event.set()
        if self.shutdown_drain_timeout_seconds > 0:
            try:
                await asyncio.wait_for(
                    self.scan_queue.join(),
                    timeout=self.shutdown_drain_timeout_seconds,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "持续深查队列未在退出期限内清空: queued=%s pending=%s",
                    self.scan_queue.qsize(),
                    len(self.scan_pending_ids),
                )
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        logger.info("持续动态深查 worker 已停止")

    async def _drain_notification_tasks(self) -> None:
        tasks = [task for task in self.notification_tasks if not task.done()]
        if not tasks:
            return

        logger.info(
            "等待后台通知任务结束: count=%s timeout=%.1fs",
            len(tasks),
            self.shutdown_drain_timeout_seconds,
        )
        done, pending = await asyncio.wait(tasks, timeout=self.shutdown_drain_timeout_seconds)
        if pending:
            logger.warning("后台通知任务未在退出期限内完成，取消剩余任务: count=%s", len(pending))
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        logger.info("后台通知任务收尾完成: completed=%s cancelled=%s", len(done), len(pending))

    async def run_once(self) -> None:
        self.total_checks += 1
        check_start = time.time()
        logger.info("【第 %s 轮检查】开始", self.total_checks)
        await self._process_pending_notifications()

        now = time.time()
        active_mode = self._dynamic_active(now)
        dynamic_limit = self._dynamic_fetch_limit(active_mode)
        dynamics = await self.client.get_topic_latest_dynamics(self.topic_id, dynamic_limit, page_delay=self.dynamic_page_delay)

        if not dynamics:
            logger.warning("本轮未获取到动态，跳过深度检查")
            return

        candidates, selection = self._select_dynamic_candidates(
            dynamics,
            requested_limit=dynamic_limit,
            active_mode=active_mode,
            now=now,
        )
        logger.info(
            "本轮滑动窗口: mode=%s requested=%s fetched=%s candidates=%s hot=%s patrol=%s pursuit=%s sentinel=%s range=%s tail_age=%s",
            selection["mode"],
            dynamic_limit,
            len(dynamics),
            len(candidates),
            selection["hot"],
            selection["patrol"],
            selection["pursuit"],
            selection["sentinel"],
            _format_depth_range(candidates),
            _format_age_minutes(_oldest_dynamic_age_minutes([item for _, item in candidates])),
        )

        if not candidates:
            logger.info("本轮没有到期的动态候选，等待下一轮")
            return

        enqueued_count = self._enqueue_scan_candidates(
            candidates,
            dynamics,
            mode=str(selection["mode"]),
            was_active=active_mode,
        )
        self._commit_dynamic_selection(selection, now)

        elapsed = time.time() - check_start
        cred_usage = ", ".join(f"{name}:{count}" for name, count in self.cred_manager.get_stats())
        logger.info(
            "【第 %s 轮检查】结束 | mode=%s | 候选动态=%s | 新入队=%s | 队列=%s | 拉取动态=%s | 调度耗时=%.1fs | 累计活动=%s | 历史事件=%s | 账号使用=[%s]",
            self.total_checks,
            selection["mode"],
            len(candidates),
            enqueued_count,
            self.scan_queue.qsize(),
            len(dynamics),
            elapsed,
            self.total_found,
            self.archive.count(),
            cred_usage,
        )

    def _enqueue_scan_candidates(
        self,
        candidates: list[tuple[int, dict[str, Any]]],
        dynamics: list[dict[str, Any]],
        mode: str,
        was_active: bool,
    ) -> int:
        self.scan_batch_sequence += 1
        batch_id = self.scan_batch_sequence
        enqueued_at = time.monotonic()
        enqueued_count = 0

        for depth, dyn_item in candidates:
            dyn_id = _dynamic_id(dyn_item)
            if not dyn_id:
                continue
            self.scan_latest_items[dyn_id] = dyn_item
            if dyn_id in self.scan_pending_ids:
                continue

            self.scan_pending_ids.add(dyn_id)
            self.scan_sequence += 1
            lane = 0 if mode == "active" or depth <= self.dynamic_hot_size else 1
            target_interval = (
                max(0.1, float(self.check_interval))
                if lane == 0
                else self.dynamic_patrol_deadline_seconds
            )
            last_completed_at = self.scan_last_completed_at.get(dyn_id)
            if last_completed_at is not None:
                deadline = last_completed_at + target_interval
            elif lane == 0:
                deadline = enqueued_at
            else:
                deadline = enqueued_at + target_interval
            self.scan_queue.put_nowait(
                (deadline, lane, self.scan_sequence, batch_id, depth, dyn_id, dyn_item)
            )
            enqueued_count += 1

        if enqueued_count:
            self.scan_batches[batch_id] = _ContinuousScanBatch(
                check_number=self.total_checks,
                mode=mode,
                dynamics=list(dynamics),
                was_active=was_active,
                selected_count=len(candidates),
                enqueued_count=enqueued_count,
                started_at=enqueued_at,
                pending_count=enqueued_count,
            )
        return enqueued_count

    async def _continuous_scan_worker(self, worker_id: int) -> None:
        while True:
            await self.scan_resume_event.wait()
            deadline, lane, sequence, batch_id, depth, dyn_id, queued_item = await self.scan_queue.get()
            del deadline, lane, sequence
            probed = False
            try:
                dyn_item = self.scan_latest_items.get(dyn_id, queued_item)
                batch = self.scan_batches.get(batch_id)
                total = batch.selected_count if batch else 1
                event_count, new_count, probed = await self._scan_dynamic(depth, total, dyn_item, worker_id)
                self.scan_last_completed_at[dyn_id] = time.monotonic()
                self._complete_scan_item(batch_id, depth, event_count, new_count, failed=False)
            except ResponseCodeException as exc:
                risk_error = self._register_scan_risk(exc)
                if not risk_error:
                    self.scan_last_completed_at[dyn_id] = time.monotonic()
                event_count, new_count, probed = _scan_exception_progress(exc)
                self._complete_scan_item(batch_id, depth, event_count, new_count, failed=True)
                log = logger.error if risk_error else logger.warning
                log(
                    "%s: worker=%s depth=%s dyn=%s stage=%s error=%s",
                    "持续深查触发风险 API 错误" if risk_error else "持续深查 API 错误，跳过当前动态",
                    worker_id,
                    depth,
                    _short_dyn_id(dyn_id),
                    _scan_exception_stage(exc),
                    exc,
                    exc_info=True,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if _is_risk_exception(exc):
                    self._register_scan_risk(exc)
                    log = logger.error
                else:
                    log = logger.warning
                event_count, new_count, probed = _scan_exception_progress(exc)
                self._complete_scan_item(batch_id, depth, event_count, new_count, failed=True)
                log(
                    "持续深查失败: worker=%s depth=%s dyn=%s stage=%s error=%s",
                    worker_id,
                    depth,
                    _short_dyn_id(dyn_id),
                    _scan_exception_stage(exc),
                    exc,
                    exc_info=True,
                )
            finally:
                self.scan_pending_ids.discard(dyn_id)
                self.scan_latest_items.pop(dyn_id, None)
                self.scan_queue.task_done()

            if (
                probed
                and self.request_delay > 0
                and self.scan_resume_event.is_set()
                and not self.scan_queue.empty()
            ):
                await asyncio.sleep(self.request_delay)

    def _register_scan_risk(self, exc: Exception) -> bool:
        if not _is_risk_exception(exc):
            return False
        if self.scan_risk_error is None:
            self.scan_risk_error = exc
        self.scan_resume_event.clear()
        return True

    def _complete_scan_item(
        self,
        batch_id: int,
        depth: int,
        event_count: int,
        new_count: int,
        failed: bool,
    ) -> None:
        batch = self.scan_batches.get(batch_id)
        if batch is None:
            return
        batch.pending_count -= 1
        batch.candidate_event_count += event_count
        batch.new_event_count += new_count
        if failed:
            batch.failed_count += 1
        if new_count > 0:
            batch.deepest_new_depth = max(batch.deepest_new_depth or depth, depth)
        if batch.pending_count > 0:
            return

        if batch.new_event_count > 0 and batch.deepest_new_depth is not None:
            self._record_dynamic_hit(
                batch.dynamics,
                batch.deepest_new_depth,
                was_active=batch.was_active,
            )
        elapsed = time.monotonic() - batch.started_at
        logger.info(
            "【第 %s 轮深查】结束 | mode=%s | 入队=%s | 候选活动=%s | 新活动=%s | 失败=%s | 耗时=%.1fs | 队列=%s",
            batch.check_number,
            batch.mode,
            batch.enqueued_count,
            batch.candidate_event_count,
            batch.new_event_count,
            batch.failed_count,
            elapsed,
            self.scan_queue.qsize(),
        )
        self.scan_batches.pop(batch_id, None)

    def _dynamic_active(self, now: float) -> bool:
        if self.dynamic_active_last_hit_at <= 0:
            return False
        if now - self.dynamic_active_last_hit_at <= self.dynamic_active_timeout_seconds:
            return True

        logger.info(
            "动态追赶会话结束: quiet=%.1fmin timeout=%.1fmin",
            (now - self.dynamic_active_last_hit_at) / 60,
            self.dynamic_active_timeout_seconds / 60,
        )
        self.dynamic_active_anchor_id = ""
        self.dynamic_active_anchor_depth = 1
        self.dynamic_active_last_hit_at = 0.0
        self.dynamic_active_last_sentinel_at = 0.0
        self.dynamic_active_exhausted = False
        return False

    def _dynamic_fetch_limit(self, active_mode: bool) -> int:
        if active_mode:
            if self.dynamic_active_exhausted:
                target_depth = self.dynamic_patrol_anchor_depth + self.dynamic_patrol_size + self.dynamic_fetch_margin
                return min(self.dynamic_feed_limit_max, max(self.dynamic_sentinel_size, target_depth))
            target_depth = self.dynamic_active_anchor_depth + self.dynamic_active_size + self.dynamic_fetch_margin
            return min(self.dynamic_feed_limit_max, max(self.dynamic_sentinel_size, target_depth))

        target_depth = self.dynamic_patrol_anchor_depth + self.dynamic_patrol_size + self.dynamic_fetch_margin
        return min(self.dynamic_feed_limit_max, max(self.dynamic_hot_size, target_depth))

    def _select_dynamic_candidates(
        self,
        dynamics: list[dict[str, Any]],
        requested_limit: int,
        active_mode: bool,
        now: float,
    ) -> tuple[list[tuple[int, dict[str, Any]]], dict[str, Any]]:
        if active_mode:
            return self._select_active_candidates(dynamics, requested_limit, now)
        return self._select_normal_candidates(dynamics, requested_limit)

    def _select_normal_candidates(
        self,
        dynamics: list[dict[str, Any]],
        requested_limit: int,
    ) -> tuple[list[tuple[int, dict[str, Any]]], dict[str, Any]]:
        hot = [(index, item) for index, item in enumerate(dynamics[: self.dynamic_hot_size], start=1)]
        patrol, patrol_state = self._select_patrol_candidates(dynamics, requested_limit)
        candidates = _merge_dynamic_candidates(hot, patrol)

        return candidates, {
            "mode": "normal",
            "hot": len(hot),
            "patrol": len(patrol),
            "pursuit": 0,
            "sentinel": 0,
            "patrol_due": True,
            **patrol_state,
        }

    def _select_patrol_candidates(
        self,
        dynamics: list[dict[str, Any]],
        requested_limit: int,
    ) -> tuple[list[tuple[int, dict[str, Any]]], dict[str, Any]]:
        patrol_start = _find_dynamic_index(
            dynamics,
            self.dynamic_patrol_anchor_id,
            self.dynamic_patrol_anchor_depth - 1,
        )
        patrol_start = max(self.dynamic_hot_size, patrol_start)
        patrol = _take_dynamic_range(
            dynamics,
            patrol_start,
            self.dynamic_patrol_size,
            self.dynamic_max_age_minutes,
        )
        reached_boundary = _range_reached_boundary(
            dynamics,
            patrol_start,
            len(patrol),
            self.dynamic_patrol_size,
            requested_limit,
            self.dynamic_max_age_minutes,
        )
        next_anchor_id = ""
        next_anchor_depth = self.dynamic_hot_size + 1
        if not reached_boundary and patrol:
            next_start = patrol_start + max(1, len(patrol) - self.dynamic_patrol_overlap)
            next_anchor_id = _dynamic_id(dynamics[next_start]) if next_start < len(dynamics) else ""
            next_anchor_depth = next_start + 1

        return patrol, {
            "next_anchor_id": next_anchor_id,
            "next_anchor_depth": next_anchor_depth,
            "reached_boundary": reached_boundary,
        }

    def _select_active_candidates(
        self,
        dynamics: list[dict[str, Any]],
        requested_limit: int,
        now: float,
    ) -> tuple[list[tuple[int, dict[str, Any]]], dict[str, Any]]:
        sentinel: list[tuple[int, dict[str, Any]]] = []
        sentinel_due = (
            self.dynamic_sentinel_size > 0
            and now - self.dynamic_active_last_sentinel_at >= self.dynamic_sentinel_interval_seconds
        )
        if sentinel_due:
            sentinel = [(index, item) for index, item in enumerate(dynamics[: self.dynamic_sentinel_size], start=1)]

        pursuit: list[tuple[int, dict[str, Any]]] = []
        patrol: list[tuple[int, dict[str, Any]]] = []
        patrol_state: dict[str, Any] = {}
        next_anchor_id = self.dynamic_active_anchor_id
        next_anchor_depth = self.dynamic_active_anchor_depth
        reached_boundary = self.dynamic_active_exhausted
        if not self.dynamic_active_exhausted:
            pursuit_start = _find_dynamic_index(
                dynamics,
                self.dynamic_active_anchor_id,
                self.dynamic_active_anchor_depth - 1,
            )
            pursuit = _take_dynamic_range(
                dynamics,
                pursuit_start,
                self.dynamic_active_size,
                self.dynamic_max_age_minutes,
            )
            reached_boundary = _range_reached_boundary(
                dynamics,
                pursuit_start,
                len(pursuit),
                self.dynamic_active_size,
                requested_limit,
                self.dynamic_max_age_minutes,
            )

        if self.dynamic_active_exhausted:
            patrol, patrol_state = self._select_patrol_candidates(dynamics, requested_limit)

        return _merge_dynamic_candidates(sentinel, pursuit, patrol), {
            "mode": "active",
            "hot": 0,
            "patrol": len(patrol),
            "pursuit": len(pursuit),
            "sentinel": len(sentinel),
            "patrol_due": bool(patrol),
            "next_anchor_id": next_anchor_id,
            "next_anchor_depth": next_anchor_depth,
            "reached_boundary": reached_boundary,
            "sentinel_due": sentinel_due,
            **patrol_state,
        }

    def _commit_dynamic_selection(self, selection: dict[str, Any], now: float) -> None:
        if selection["mode"] == "normal":
            self._commit_patrol_selection(selection)
            return

        if selection.get("patrol_due"):
            self._commit_patrol_selection(selection)
        if selection.get("sentinel_due"):
            self.dynamic_active_last_sentinel_at = now
        self.dynamic_active_anchor_id = str(selection["next_anchor_id"])
        self.dynamic_active_anchor_depth = int(selection["next_anchor_depth"])
        reached_boundary = bool(selection["reached_boundary"])
        if reached_boundary and not self.dynamic_active_exhausted:
            logger.info("动态追赶到达边界")
        self.dynamic_active_exhausted = reached_boundary

    def _commit_patrol_selection(self, selection: dict[str, Any]) -> None:
        self.dynamic_patrol_anchor_id = str(selection.get("next_anchor_id", ""))
        self.dynamic_patrol_anchor_depth = int(selection.get("next_anchor_depth", self.dynamic_hot_size + 1))

    def _record_dynamic_hit(
        self,
        dynamics: list[dict[str, Any]],
        deepest_new_depth: int,
        was_active: bool,
    ) -> None:
        now = time.time()
        self.dynamic_active_last_hit_at = now
        hit_index = min(max(0, deepest_new_depth - 1), len(dynamics) - 1)
        pursuit_start = max(0, hit_index - self.dynamic_active_overlap)
        self.dynamic_active_anchor_id = _dynamic_id(dynamics[pursuit_start])
        self.dynamic_active_anchor_depth = pursuit_start + 1
        self.dynamic_active_exhausted = False
        if was_active:
            logger.info(
                "动态追赶锚点更新: hit_depth=%s start_depth=%s timeout=%.1fmin",
                deepest_new_depth,
                self.dynamic_active_anchor_depth,
                self.dynamic_active_timeout_seconds / 60,
            )
            return

        self.dynamic_active_last_sentinel_at = now
        logger.info(
            "动态追赶会话启动: hit_depth=%s start_depth=%s timeout=%.1fmin",
            deepest_new_depth,
            self.dynamic_active_anchor_depth,
            self.dynamic_active_timeout_seconds / 60,
        )

    async def _scan_dynamics(self, dynamics: list[tuple[int, dict[str, Any]]]) -> tuple[int, int, int | None]:
        total = len(dynamics)
        worker_count = min(self.check_workers, total)
        queue: asyncio.Queue[tuple[int, dict[str, Any]]] = asyncio.Queue()
        for depth, dyn_item in dynamics:
            queue.put_nowait((depth, dyn_item))

        stop_event = asyncio.Event()
        results: list[tuple[int, int, int]] = []
        risk_errors: list[Exception] = []

        async def worker(worker_id: int) -> None:
            while not stop_event.is_set():
                try:
                    index, dyn_item = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return

                try:
                    event_count, new_count, probed = await self._scan_dynamic(index, total, dyn_item, worker_id)
                    results.append((index, event_count, new_count))
                    if probed and not queue.empty() and self.request_delay > 0:
                        await asyncio.sleep(self.request_delay)
                except ResponseCodeException as exc:
                    stop_event.set()
                    risk_errors.append(exc)
                    logger.error(
                        "动态查询触发 API 错误，停止未开始的任务: round=%s worker=%s depth=%s batch=%s dyn=%s stage=%s error=%s",
                        self.total_checks,
                        worker_id,
                        index,
                        total,
                        _short_dyn_id(_dynamic_id(dyn_item)),
                        _scan_exception_stage(exc),
                        exc,
                        exc_info=True,
                    )
                except Exception as exc:
                    if _is_risk_exception(exc):
                        stop_event.set()
                        risk_errors.append(exc)
                        logger.error(
                            "动态查询触发风险信号，停止未开始的任务: round=%s worker=%s depth=%s batch=%s dyn=%s stage=%s error=%s",
                            self.total_checks,
                            worker_id,
                            index,
                            total,
                            _short_dyn_id(_dynamic_id(dyn_item)),
                            _scan_exception_stage(exc),
                            exc,
                            exc_info=True,
                        )
                    else:
                        logger.warning(
                            "动态查询失败: round=%s worker=%s depth=%s batch=%s dyn=%s stage=%s error=%s",
                            self.total_checks,
                            worker_id,
                            index,
                            total,
                            _short_dyn_id(_dynamic_id(dyn_item)),
                            _scan_exception_stage(exc),
                            exc,
                            exc_info=True,
                        )
                finally:
                    queue.task_done()

        tasks = [asyncio.create_task(worker(worker_id)) for worker_id in range(1, worker_count + 1)]
        if tasks:
            await asyncio.gather(*tasks)

        if risk_errors:
            raise risk_errors[0]

        candidate_count = sum(item[1] for item in results)
        new_count = sum(item[2] for item in results)
        deepest_new_depth = max((item[0] for item in results if item[2] > 0), default=None)
        return candidate_count, new_count, deepest_new_depth

    async def _scan_dynamic(
        self,
        depth: int,
        total: int,
        dyn_item: dict[str, Any],
        worker_id: int,
    ) -> tuple[int, int, bool]:
        context = extract_dynamic_context(dyn_item)
        dyn_id = context["dynamic_id"]
        if not dyn_id:
            logger.info("跳过缺少动态 ID 的候选项: depth=%s batch=%s", depth, total)
            return 0, 0, False

        logger.debug(
            "检查动态 depth=%s batch=%s | worker=%s | dyn=%s | author=%s(%s) | pub=%s | stat=%s | text=%s",
            depth,
            total,
            worker_id,
            _short_dyn_id(dyn_id),
            context["author_name"],
            context["author_mid"],
            context["pub_time"] or context["pub_ts"],
            context["stat_summary"],
            _clip(context["text"], 80),
        )

        event_count, new_count = await self._handle_discovered_events(self._build_publish_events(context))
        reaction_probe = self.max_reaction_pages > 0 and (
            _count_positive(context["stat_like"]) or _count_positive(context["stat_forward"])
        )
        comment_probe = self.max_comment_pages > 0 and _count_positive(context["stat_comment"])
        probed = False

        if reaction_probe:
            probed = True
            credential, cred_name = self.cred_manager.get_credential()
            try:
                reaction_events, reaction_stats = await self.client.find_target_reactions(
                    dyn_id=dyn_id,
                    target_uids=self.target_uids,
                    credential=credential,
                    cred_name=cred_name,
                    max_pages=self.max_reaction_pages,
                    page_delay=self.request_delay,
                )
            except Exception as exc:
                _tag_scan_exception(exc, "reaction")
                _tag_scan_progress(exc, event_count, new_count, probed)
                raise
            logger.debug("互动检查统计: dyn=%s stats=%s", _short_dyn_id(dyn_id), reaction_stats)
            reaction_candidates = [self._build_reaction_event(context, event) for event in reaction_events]
            reaction_count, reaction_new_count = await self._handle_discovered_events(reaction_candidates)
            event_count += reaction_count
            new_count += reaction_new_count
            if comment_probe and self.request_delay > 0:
                await asyncio.sleep(self.request_delay)
        else:
            logger.debug("跳过互动检查: dyn=%s like=%s forward=%s", _short_dyn_id(dyn_id), context["stat_like"], context["stat_forward"])

        if comment_probe:
            probed = True
            credential, cred_name = self.cred_manager.get_credential()
            try:
                comment_events, comment_stats = await self.client.find_target_comments(
                    dyn_id=dyn_id,
                    target_uids=self.target_uids,
                    credential=credential,
                    cred_name=cred_name,
                    max_pages=self.max_comment_pages,
                    max_sub_pages=self.max_sub_comment_pages,
                    sub_page_size=self.sub_comment_page_size,
                    page_delay=self.request_delay,
                )
            except Exception as exc:
                _tag_scan_exception(exc, "comment")
                _tag_scan_progress(exc, event_count, new_count, probed)
                raise
            logger.debug("评论检查统计: dyn=%s stats=%s", _short_dyn_id(dyn_id), comment_stats)
            comment_candidates = [self._build_comment_event(context, event) for event in comment_events]
            comment_count, comment_new_count = await self._handle_discovered_events(comment_candidates)
            event_count += comment_count
            new_count += comment_new_count
        else:
            logger.debug("跳过评论检查: dyn=%s comment=%s", _short_dyn_id(dyn_id), context["stat_comment"])

        if event_count:
            logger.info("动态命中目标活动候选: dyn=%s count=%s", _short_dyn_id(dyn_id), event_count)
        return event_count, new_count, probed

    async def _handle_discovered_events(self, events: list[dict[str, Any]]) -> tuple[int, int]:
        new_count = 0
        for event in events:
            if await self._handle_event(event):
                new_count += 1
        return len(events), new_count

    def _build_publish_events(self, context: dict[str, Any]) -> list[dict[str, Any]]:
        author_mid = str(context["author_mid"])
        events = []
        for uid in self.target_uids:
            if author_mid != str(uid):
                continue

            discovered_at = now_china_time()
            events.append(
                {
                    **base_event(context, self.topic_id),
                    "event_id": f"topic:{self.topic_id}:dynamic:{context['dynamic_id']}:uid:{uid}:publish",
                    "event_type": "publish",
                    "target_uid": uid,
                    "target_name": context["author_name"],
                    "action_text": "发布",
                    "action_desc": "",
                    "discovered_at": discovered_at,
                    "content": context["text"] or "(无正文摘要)",
                    "evidence": "目标用户是该话题动态作者",
                }
            )
        return events

    def _build_reaction_event(self, context: dict[str, Any], reaction_event: dict[str, Any]) -> dict[str, Any]:
        discovered_at = now_china_time()
        event_type = str(reaction_event["event_type"])
        uid = int(reaction_event["target_uid"])
        action_text = str(reaction_event.get("action_text") or "")
        action_desc = str(reaction_event.get("action_desc") or "")
        return {
            **base_event(context, self.topic_id),
            "event_id": f"topic:{self.topic_id}:dynamic:{context['dynamic_id']}:uid:{uid}:{event_type}",
            "event_type": event_type,
            "target_uid": uid,
            "target_name": reaction_event.get("target_name") or "",
            "action_text": action_text,
            "action_desc": action_desc,
            "discovered_at": discovered_at,
            "content": context["text"] or "(无正文摘要)",
            "evidence": f"互动列表命中: {action_text}{f' ({action_desc})' if action_desc else ''}",
            "raw": reaction_event.get("raw", {}),
        }

    def _build_comment_event(self, context: dict[str, Any], comment_event: dict[str, Any]) -> dict[str, Any]:
        discovered_at = now_china_time()
        uid = int(comment_event["target_uid"])
        comment_id = str(comment_event.get("comment_id") or _hash_text(comment_event.get("content", "")))
        return {
            **base_event(context, self.topic_id),
            "event_id": f"topic:{self.topic_id}:dynamic:{context['dynamic_id']}:uid:{uid}:comment:{comment_id}",
            "event_type": "comment",
            "comment_id": comment_id,
            "comment_level": comment_event.get("comment_level") or "root",
            "root_comment_id": comment_event.get("root_comment_id") or "",
            "parent_comment_id": comment_event.get("parent_comment_id") or "",
            "target_uid": uid,
            "target_name": comment_event.get("target_name") or "",
            "avatar_url": comment_event.get("avatar_url") or "",
            "commented_at": comment_event.get("commented_at") or discovered_at,
            "discovered_at": discovered_at,
            "comment_text": comment_event.get("content") or "",
            "content": comment_event.get("content") or "",
            "evidence": "评论区命中目标用户子评论" if comment_event.get("comment_level") == "sub" else "评论区命中目标用户评论",
            "raw": comment_event.get("raw", {}),
        }

    async def _handle_event(self, event: dict[str, Any]) -> bool:
        event_id = str(event["event_id"])
        if event_id in self.recent_event_ids or self.archive.has_event(event_id):
            logger.debug("活动已处理，跳过: %s", event_id)
            return False

        if not self.archive.append_event(event):
            logger.debug("活动已被 SQLite 留档，跳过推送: %s", event_id)
            return False

        self._remember_event_id(event_id)
        self.total_found += 1

        label = EVENT_LABELS.get(event["event_type"], str(event["event_type"]))
        logger.info(
            "发现目标用户活动 | type=%s | uid=%s | dyn=%s | discovered_at=%s | content=%s",
            label,
            event["target_uid"],
            _short_dyn_id(event["dynamic_id"]),
            event["discovered_at"],
            _clip(event["content"], 120),
        )
        event_table = event_table_for(event)
        if not self.notifier.enabled:
            self.archive.mark_event_notification_disabled(event_table, event_id)
            logger.info("OneBot 未启用，活动仅写入 SQLite: event_id=%s", event_id)
            return True

        message = format_event_message(event)
        planned_image_path = ""
        if self._should_capture_comment_screenshot(event):
            planned_image_path = str(self._comment_screenshot_output_path(event))

        outbox_id = self.archive.enqueue_notification(event_table, event_id, message, planned_image_path)
        if outbox_id:
            if planned_image_path:
                self.pending_screenshot_outbox_ids.add(outbox_id)
                self._schedule_notification_task(
                    self._capture_and_send_comment_notification(dict(event), event_table, event_id, outbox_id),
                    event_id,
                )
            else:
                self._schedule_notification_task(self._send_queued_notification(event_table, event_id), event_id)
        return True

    def _remember_event_id(self, event_id: str) -> None:
        if self.recent_event_cache_size <= 0 or event_id in self.recent_event_ids:
            return
        self.recent_event_ids.add(event_id)
        self.recent_event_order.append(event_id)
        while len(self.recent_event_order) > self.recent_event_cache_size:
            self.recent_event_ids.discard(self.recent_event_order.popleft())

    async def _process_pending_notifications(self) -> None:
        if not self.notifier.enabled:
            return
        records = self.archive.get_pending_notifications(self.notification_retry_limit)
        if not records:
            return

        logger.info("调度补发待通知: count=%s", len(records))
        for record in records:
            self._schedule_notification_task(self._send_notification_record(record), str(record["event_id"]))

    def _schedule_notification_task(self, coro: Any, event_id: str) -> None:
        task = asyncio.create_task(coro)
        self.notification_tasks.add(task)

        def _cleanup(done: asyncio.Task[None]) -> None:
            self.notification_tasks.discard(done)
            try:
                done.result()
            except asyncio.CancelledError:
                logger.debug("通知任务已取消: event_id=%s", event_id)
            except Exception as exc:
                logger.warning("通知任务异常: event_id=%s error=%s", event_id, exc, exc_info=True)

        task.add_done_callback(_cleanup)

    async def _send_queued_notification(self, event_table: str, event_id: str) -> None:
        record = self.archive.get_notification(event_table, event_id)
        if record:
            await self._send_notification_record(record)

    async def _capture_and_send_comment_notification(
        self,
        event: dict[str, Any],
        event_table: str,
        event_id: str,
        outbox_id: int,
    ) -> None:
        screenshot_path: Path | None = None
        try:
            screenshot_path = await self._capture_comment_screenshot_with_timeout(event)

            if screenshot_path:
                event["screenshot_path"] = str(screenshot_path)
                self.archive.update_comment_screenshot_path(event_id, str(screenshot_path))
                self.archive.update_notification_image_path(outbox_id, str(screenshot_path))
            else:
                self.archive.update_notification_image_path(outbox_id, "")
        finally:
            self.pending_screenshot_outbox_ids.discard(outbox_id)

        record = self.archive.get_notification(event_table, event_id)
        if record:
            await self._send_notification_record(record)

    async def _capture_comment_screenshot_with_timeout(self, event: dict[str, Any]) -> Path | None:
        fallback_reason = "capture_failed"
        try:
            result = await asyncio.wait_for(
                self._maybe_capture_comment_screenshot(event),
                timeout=self.screenshot_total_timeout_seconds,
            )
            if result:
                return result
        except asyncio.TimeoutError:
            logger.warning(
                "评论截图超过总等待预算，改生成 API 提示图: event_id=%s timeout=%.1fs",
                event.get("event_id"),
                self.screenshot_total_timeout_seconds,
            )
            fallback_reason = "total_timeout"
        return await self._render_comment_screenshot_fallback(event, fallback_reason)

    async def _render_comment_screenshot_fallback(self, event: dict[str, Any], reason: str) -> Path | None:
        output_path = self._comment_screenshot_output_path(event)
        raw = event.get("raw") or {}
        try:
            return await asyncio.wait_for(
                self.screenshot_pool.render_fallback(
                    commenter_name=str(event.get("target_name") or "用户"),
                    comment_text=str(event.get("comment_text") or event.get("content") or ""),
                    commented_at=str(event.get("commented_at") or event.get("discovered_at") or ""),
                    avatar_url=str(event.get("avatar_url") or raw.get("avatar_url") or ""),
                    output_path=output_path,
                    event_id=str(event.get("event_id") or ""),
                ),
                timeout=self.screenshot_fallback_timeout_seconds,
            )
        except Exception as exc:
            if output_path.exists():
                try:
                    output_path.unlink()
                except OSError:
                    logger.debug("删除失败的 API 提示图失败: path=%s", output_path, exc_info=True)
            logger.warning(
                "API 提示图生成失败，继续发送文字通知: event_id=%s reason=%s error=%s",
                event.get("event_id"),
                reason,
                _format_exception(exc),
                exc_info=True,
            )
            return None

    async def _send_notification_record(self, record: dict[str, Any]) -> None:
        outbox_id = int(record["outbox_id"])
        if outbox_id in self.active_notification_outbox_ids:
            logger.debug("通知已在发送中，跳过重复调度: outbox_id=%s", outbox_id)
            return
        if outbox_id in self.pending_screenshot_outbox_ids:
            logger.debug("通知截图仍在生成，跳过本次补发: outbox_id=%s", outbox_id)
            return

        self.active_notification_outbox_ids.add(outbox_id)
        try:
            image_path = record.get("image_path") or None
            if image_path and not Path(image_path).exists():
                logger.warning("通知截图文件不存在，自动降级为文字发送: outbox_id=%s image=%s", outbox_id, image_path)
                self.archive.update_notification_image_path(outbox_id, "")
                if record.get("event_table") == "comment_events":
                    self.archive.update_comment_screenshot_path(str(record["event_id"]), "")
                image_path = None

            async with self.notification_semaphore:
                result = await self.notifier.send(str(record["message"]), image_path=image_path)
            if result:
                self.archive.mark_notification_sent(outbox_id, now_china_time(), result.message_id)
                return
            self.archive.mark_notification_failed(outbox_id, result.error or "OneBot 推送失败", now_china_time())
        finally:
            self.active_notification_outbox_ids.discard(outbox_id)

    def _should_capture_comment_screenshot(self, event: dict[str, Any]) -> bool:
        return bool(event.get("event_type") == "comment" and self.comment_screenshot_enabled)

    def _comment_screenshot_output_path(self, event: dict[str, Any]) -> Path:
        return screenshot_path_for_event(config.SCREENSHOT_DIR, str(event["event_id"]))

    async def _maybe_capture_comment_screenshot(self, event: dict[str, Any]) -> Path | None:
        if event.get("event_type") != "comment" or not self.comment_screenshot_enabled:
            return None

        try:
            configured_credential = str(getattr(config, "SCREENSHOT_CREDENTIAL_FILE", "") or "").strip()
            if configured_credential:
                credential_file = Path(configured_credential)
            else:
                credential_file = first_credential_file(config.CREDENTIALS_DIR)

            output_path = self._comment_screenshot_output_path(event)
            last_error: Exception | None = None
            for attempt in range(1, self.screenshot_retry_attempts + 1):
                try:
                    logger.info(
                        "开始评论截图: event_id=%s attempt=%s/%s timeout=%.1fs",
                        event.get("event_id"),
                        attempt,
                        self.screenshot_retry_attempts,
                        self.screenshot_attempt_timeout_seconds,
                    )
                    result = await self.screenshot_pool.capture(
                        dynamic_url=str(event["dynamic_url"]),
                        comment_text=str(event.get("content") or ""),
                        output_path=output_path,
                        credential_file=credential_file,
                        comment_id=str(event.get("raw", {}).get("rpid") or ""),
                        comment_level=str(event.get("comment_level") or ""),
                        root_comment_id=str(event.get("raw", {}).get("root") or ""),
                        timeout_ms=int(getattr(config, "SCREENSHOT_TIMEOUT_MS", 20000)),
                        event_id=str(event.get("event_id") or ""),
                        queue_timeout_seconds=self.screenshot_queue_timeout_seconds,
                        execution_timeout_seconds=self.screenshot_attempt_timeout_seconds,
                    )
                    if attempt > 1:
                        logger.info("评论截图重试成功: event_id=%s attempt=%s", event.get("event_id"), attempt)
                    return result
                except Exception as exc:
                    last_error = exc
                    if output_path.exists():
                        try:
                            output_path.unlink()
                        except OSError:
                            logger.debug("删除失败截图文件失败: path=%s", output_path, exc_info=True)

                    if attempt >= self.screenshot_retry_attempts:
                        break

                    logger.warning(
                        "评论截图失败，准备重试: event_id=%s attempt=%s/%s error=%s",
                        event.get("event_id"),
                        attempt,
                        self.screenshot_retry_attempts,
                        _format_exception(exc),
                    )
                    if self.screenshot_retry_delay_seconds > 0:
                        await asyncio.sleep(self.screenshot_retry_delay_seconds)

            if last_error:
                logger.warning(
                    "评论截图失败，改生成 API 提示图: event_id=%s attempts=%s error=%s",
                    event.get("event_id"),
                    self.screenshot_retry_attempts,
                    _format_exception(last_error),
                    exc_info=True,
                )
            return None
        except Exception as exc:
            logger.warning("评论截图失败，改生成 API 提示图: event_id=%s error=%s", event.get("event_id"), exc, exc_info=True)
            return None

    def _log_startup(self) -> None:
        logger.info("=" * 72)
        logger.info("B站话题用户活动监控启动")
        logger.info("话题 ID: %s", self.topic_id)
        logger.info("目标用户 UID: %s", self.target_uids)
        logger.info("目标话题轮询周期: %s 秒 | 请求延迟: %s 秒", self.check_interval, self.request_delay)
        logger.info(
            "滑动动态窗口: hot=%s patrol=%s overlap=%s active=%s overlap=%s sentinel=%s/%ss max_age=%.0fh fetch_max=%s",
            self.dynamic_hot_size,
            self.dynamic_patrol_size,
            self.dynamic_patrol_overlap,
            self.dynamic_active_size,
            self.dynamic_active_overlap,
            self.dynamic_sentinel_size,
            self.dynamic_sentinel_interval_seconds,
            self.dynamic_max_age_minutes / 60,
            self.dynamic_feed_limit_max,
        )
        logger.info(
            "持续动态深查 worker: %s | patrol_deadline=%.0fs | active_timeout=%.0fmin | 互动页预算: %s | 评论页预算: %s | 子评论页预算: %s",
            self.check_workers,
            self.dynamic_patrol_deadline_seconds,
            self.dynamic_active_timeout_seconds / 60,
            self.max_reaction_pages,
            self.max_comment_pages,
            self.max_sub_comment_pages,
        )
        logger.info("凭据数量: %s | 多账号轮询: %s", len(self.cred_manager.credentials), "启用" if config.USE_MULTI_CREDENTIAL else "禁用")
        logger.info(
            "OneBot 推送: %s | 类型: %s | 目标: %s | timeout=%ss",
            "启用" if config.ENABLE_ONEBOT else "禁用",
            config.ONEBOT_TARGET_TYPE,
            config.ONEBOT_TARGET_ID,
            self.onebot_timeout_seconds,
        )
        logger.info("日志文件: %s", config.LOG_FILE)
        logger.info("活动留档数据库: %s", self.archive.path)
        logger.info(
            "评论截图: %s | 目录: %s | persistent_browser=true | workers=%s | retry=%s | queue_timeout=%.1fs | attempt_timeout=%.1fs | total_timeout=%.1fs | fallback_timeout=%.1fs | retry_delay=%.1fs",
            "启用" if self.comment_screenshot_enabled else "禁用",
            getattr(config, "SCREENSHOT_DIR", "N/A"),
            self.screenshot_workers,
            self.screenshot_retry_attempts,
            self.screenshot_queue_timeout_seconds,
            self.screenshot_attempt_timeout_seconds,
            self.screenshot_total_timeout_seconds,
            self.screenshot_fallback_timeout_seconds,
            self.screenshot_retry_delay_seconds,
        )
        logger.info("=" * 72)


def setup_logging() -> None:
    log_file = Path(config.LOG_FILE)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_level_name = str(getattr(config, "LOG_LEVEL", "INFO")).upper()
    log_level = getattr(logging, log_level_name, logging.INFO)
    log_max_bytes = max(0, int(getattr(config, "LOG_MAX_BYTES", 100 * 1024 * 1024)))
    log_backup_count = max(0, int(getattr(config, "LOG_BACKUP_COUNT", 14)))

    formatter = ChinaTimeFormatter(
        "%(asctime)s - [%(levelname)s] %(name)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    if log_max_bytes:
        file_handler: logging.Handler = RotatingFileHandler(
            log_file,
            maxBytes=log_max_bytes,
            backupCount=log_backup_count,
            encoding="utf-8",
        )
    else:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")

    handlers: list[logging.Handler] = [
        file_handler,
        logging.StreamHandler(),
    ]
    for handler in handlers:
        handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.setLevel(log_level)
    for handler in handlers:
        root_logger.addHandler(handler)


class ChinaTimeFormatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        return format_china_datetime(record.created, datefmt)


def extract_dynamic_context(dyn_item: dict[str, Any]) -> dict[str, Any]:
    modules = dyn_item.get("modules", {}) or {}
    author = modules.get("module_author", {}) or {}
    stat = modules.get("module_stat", {}) or {}
    module_dynamic = modules.get("module_dynamic", {}) or {}
    text = _extract_dynamic_text(module_dynamic)
    dyn_id = str(dyn_item.get("id_str") or dyn_item.get("id") or "")

    return {
        "dynamic_id": dyn_id,
        "dynamic_url": f"https://t.bilibili.com/{dyn_id}" if dyn_id else "",
        "dynamic_type": dyn_item.get("type", ""),
        "author_name": author.get("name", "未知"),
        "author_mid": author.get("mid", ""),
        "pub_time": author.get("pub_time", ""),
        "pub_ts": author.get("pub_ts", ""),
        "text": text,
        "stat_like": _stat_count(stat, "like"),
        "stat_comment": _stat_count(stat, "comment"),
        "stat_forward": _stat_count(stat, "forward"),
        "stat_summary": f"like={_stat_count(stat, 'like')} comment={_stat_count(stat, 'comment')} forward={_stat_count(stat, 'forward')}",
    }


def base_event(context: dict[str, Any], topic_id: int) -> dict[str, Any]:
    return {
        "topic_id": topic_id,
        "dynamic_id": context["dynamic_id"],
        "dynamic_url": context["dynamic_url"],
        "dynamic_type": context["dynamic_type"],
        "dynamic_author_mid": context["author_mid"],
        "dynamic_author_name": context["author_name"],
        "dynamic_text": context["text"],
        "dynamic_pub_time": context["pub_time"],
        "dynamic_pub_ts": context["pub_ts"],
        "dynamic_stat": {
            "like": context["stat_like"],
            "comment": context["stat_comment"],
            "forward": context["stat_forward"],
        },
    }


def _oldest_dynamic_age_minutes(dynamics: list[dict[str, Any]]) -> float | None:
    if not dynamics:
        return None
    context = extract_dynamic_context(dynamics[-1])
    return _dynamic_age_minutes(context)


def _dynamic_age_minutes(context: dict[str, Any]) -> float | None:
    pub_ts = context.get("pub_ts")
    try:
        timestamp = float(pub_ts)
        if timestamp > 10_000_000_000:
            timestamp = timestamp / 1000
        if timestamp > 0:
            return max(0.0, (time.time() - timestamp) / 60)
    except (TypeError, ValueError):
        pass
    return _relative_age_minutes(str(context.get("pub_time") or ""))


def _relative_age_minutes(value: str) -> float | None:
    text = value.strip()
    if not text:
        return None
    if "刚刚" in text:
        return 0.0
    match = re_search_int(r"(\d+)\s*分钟前", text)
    if match is not None:
        return float(match)
    match = re_search_int(r"(\d+)\s*小时前", text)
    if match is not None:
        return float(match * 60)
    match = re_search_int(r"(\d+)\s*天前", text)
    if match is not None:
        return float(match * 1440)
    return None


def re_search_int(pattern: str, text: str) -> int | None:
    match = re.search(pattern, text)
    if not match:
        return None
    return int(match.group(1))


def _format_age_minutes(value: float | None) -> str:
    if value is None:
        return "unknown"
    if value < 60:
        return f"{value:.0f}min"
    return f"{value / 60:.1f}h"


def format_event_message(event: dict[str, Any]) -> str:
    label = EVENT_LABELS.get(event["event_type"], str(event["event_type"]))
    dynamic_text = str(event.get("dynamic_text") or event.get("content") or "(无正文摘要)")
    lines = [
        f"[星家动态] {label}",
        f"动态作者: {event.get('dynamic_author_name') or '-'}",
        f"动态内容: {_clip(dynamic_text, 50)}",
    ]
    if event.get("event_type") == "comment":
        comment_text = str(event.get("comment_text") or event.get("content") or "")
        lines.append(f"评论内容: {_clip(comment_text, 80)}")
    lines.append(f"链接: {event.get('dynamic_url') or '-'}")
    return "\n".join(lines)


def _extract_dynamic_text(module_dynamic: dict[str, Any]) -> str:
    desc = module_dynamic.get("desc") or {}
    if isinstance(desc, dict) and desc.get("text"):
        return _normalize_text(str(desc["text"]))

    major = module_dynamic.get("major") or {}
    opus = major.get("opus") or {}
    summary = opus.get("summary") or {}
    if isinstance(summary, dict) and summary.get("text"):
        return _normalize_text(str(summary["text"]))

    archive = major.get("archive") or {}
    if isinstance(archive, dict):
        title = archive.get("title") or ""
        desc_text = archive.get("desc") or ""
        return _normalize_text(f"{title} {desc_text}".strip())

    return ""


def _stat_count(stat: dict[str, Any], key: str) -> Any:
    value = stat.get(key) or {}
    if isinstance(value, dict):
        return value.get("count", 0)
    return 0


def _count_positive(value: Any) -> bool:
    if value in (None, "", 0, "0"):
        return False
    try:
        return int(value) > 0
    except (TypeError, ValueError):
        return True


def _format_pub_ts(value: Any) -> str:
    if not value:
        return ""
    return format_china_timestamp(value)


def _normalize_text(text: str) -> str:
    return " ".join(text.split())


def _clip(text: str, limit: int) -> str:
    text = _normalize_text(text)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _hash_text(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _dynamic_id(dyn_item: dict[str, Any]) -> str:
    return str(dyn_item.get("id_str") or dyn_item.get("id") or "")


def _find_dynamic_index(
    dynamics: list[dict[str, Any]],
    anchor_id: str,
    fallback_index: int,
) -> int:
    if anchor_id:
        for index, item in enumerate(dynamics):
            if _dynamic_id(item) == anchor_id:
                return index
    if not dynamics:
        return 0
    return min(max(0, fallback_index), len(dynamics) - 1)


def _take_dynamic_range(
    dynamics: list[dict[str, Any]],
    start: int,
    count: int,
    max_age_minutes: float,
) -> list[tuple[int, dict[str, Any]]]:
    selected: list[tuple[int, dict[str, Any]]] = []
    for index in range(max(0, start), min(len(dynamics), max(0, start) + max(0, count))):
        item = dynamics[index]
        age = _dynamic_age_minutes(extract_dynamic_context(item))
        if age is not None and age > max_age_minutes:
            break
        selected.append((index + 1, item))
    return selected


def _merge_dynamic_candidates(
    *groups: list[tuple[int, dict[str, Any]]],
) -> list[tuple[int, dict[str, Any]]]:
    merged: list[tuple[int, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    for group in groups:
        for depth, item in group:
            dyn_id = _dynamic_id(item)
            key = dyn_id or f"depth:{depth}"
            if key in seen_ids:
                continue
            seen_ids.add(key)
            merged.append((depth, item))
    return merged


def _range_reached_boundary(
    dynamics: list[dict[str, Any]],
    start: int,
    selected_count: int,
    requested_count: int,
    fetched_limit: int,
    max_age_minutes: float,
) -> bool:
    next_index = max(0, start) + selected_count
    if selected_count < requested_count:
        return True
    if next_index >= len(dynamics):
        return True
    next_age = _dynamic_age_minutes(extract_dynamic_context(dynamics[next_index]))
    return next_age is not None and next_age > max_age_minutes


def _format_depth_range(candidates: list[tuple[int, dict[str, Any]]]) -> str:
    if not candidates:
        return "-"
    depths = [depth for depth, _ in candidates]
    return f"{min(depths)}-{max(depths)}"


def _short_dyn_id(dyn_id: str) -> str:
    return f"{dyn_id[:12]}.." if len(dyn_id) > 12 else dyn_id


def _is_risk_exception(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in text for marker in ("-352", "-412", "-509", "412", "429", "403", "验证码", "captcha", "login", "登录", "未登录"))


def _format_exception(exc: BaseException) -> str:
    message = str(exc)
    return message if message else type(exc).__name__


def _tag_scan_exception(exc: BaseException, stage: str) -> None:
    try:
        setattr(exc, "scan_stage", stage)
    except Exception:
        return


def _tag_scan_progress(exc: BaseException, event_count: int, new_count: int, probed: bool) -> None:
    try:
        setattr(exc, "scan_event_count", event_count)
        setattr(exc, "scan_new_count", new_count)
        setattr(exc, "scan_probed", probed)
    except Exception:
        return


def _scan_exception_progress(exc: BaseException) -> tuple[int, int, bool]:
    return (
        int(getattr(exc, "scan_event_count", 0)),
        int(getattr(exc, "scan_new_count", 0)),
        bool(getattr(exc, "scan_probed", False)),
    )


def _scan_exception_stage(exc: BaseException) -> str:
    return str(getattr(exc, "scan_stage", "dynamic"))


async def async_main() -> None:
    setup_logging()
    monitor = TopicUserMonitor()
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(stop_signal, monitor.request_stop, stop_signal.name)
        except (NotImplementedError, RuntimeError):
            logger.debug("当前平台不支持 asyncio 信号处理: %s", stop_signal.name)
    await monitor.run_forever()


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        logger.info("监控已停止")


if __name__ == "__main__":
    main()
