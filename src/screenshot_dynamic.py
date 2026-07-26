from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import re
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


logger = logging.getLogger(__name__)

SCREENSHOT_FONT_FAMILY = (
    '"Noto Sans CJK SC", "Noto Sans SC", "Microsoft YaHei", '
    '"PingFang SC", "WenQuanYi Zen Hei", sans-serif'
)

COMMENT_SELECTORS = "bili-comment-thread-renderer, bili-comment-renderer, bili-comment-reply-renderer"
FALLBACK_VIEWPORT_WIDTH = 1200
FALLBACK_MIN_HEIGHT = 306


@dataclass
class _ScreenshotWorkerSlot:
    worker_id: int
    context: Any | None = None
    page: Any | None = None
    browser_generation: int = -1
    completed_captures: int = 0
    credential_key: str = ""


class CommentScreenshotBrowserPool:
    """Keep Chromium and a small set of isolated screenshot pages warm."""

    def __init__(
        self,
        workers: int = 2,
        viewport_width: int = 1000,
        viewport_height: int = 1400,
        device_scale_factor: int = 2,
        block_media: bool = True,
        page_recycle_after: int = 50,
    ):
        self.workers = max(1, int(workers))
        self.viewport_width = int(viewport_width)
        self.viewport_height = int(viewport_height)
        self.device_scale_factor = int(device_scale_factor)
        self.block_media = bool(block_media)
        self.page_recycle_after = max(0, int(page_recycle_after))

        self._start_lock = asyncio.Lock()
        self._playwright: Any | None = None
        self._browser: Any | None = None
        self._browser_generation = 0
        self._closed = False
        self._fallback_lock = asyncio.Lock()
        self._slots = [_ScreenshotWorkerSlot(index) for index in range(1, self.workers + 1)]
        self._available: asyncio.Queue[_ScreenshotWorkerSlot] = asyncio.Queue()
        for slot in self._slots:
            self._available.put_nowait(slot)

    async def start(self) -> None:
        await self._ensure_browser()
        await asyncio.gather(*(self._prepare_slot(slot) for slot in self._slots))
        logger.info(
            "评论截图浏览器池就绪: workers=%s persistent_browser=true block_media=%s page_recycle_after=%s",
            self.workers,
            self.block_media,
            self.page_recycle_after,
        )

    async def close(self) -> None:
        async with self._start_lock:
            self._closed = True
            for slot in self._slots:
                await self._close_slot(slot, close_context=True)
            if self._browser is not None:
                with suppress(Exception):
                    await self._browser.close()
                self._browser = None
            if self._playwright is not None:
                with suppress(Exception):
                    await self._playwright.stop()
                self._playwright = None
        logger.info("评论截图浏览器池已关闭")

    async def capture(
        self,
        dynamic_url: str,
        comment_text: str,
        output_path: str | Path,
        credential_file: str | Path,
        comment_id: str = "",
        comment_level: str = "",
        root_comment_id: str = "",
        timeout_ms: int = 20000,
        event_id: str = "",
        queue_timeout_seconds: float | None = None,
        execution_timeout_seconds: float | None = None,
    ) -> Path:
        await self._ensure_browser()
        queue_started = time.perf_counter()
        try:
            if queue_timeout_seconds is None:
                slot = await self._available.get()
            else:
                slot = await asyncio.wait_for(
                    self._available.get(),
                    timeout=max(0.001, float(queue_timeout_seconds)),
                )
        except asyncio.TimeoutError:
            logger.warning(
                "等待评论截图 worker 超时: event_id=%s timeout=%.2fs busy=%s/%s",
                event_id or "-",
                float(queue_timeout_seconds or 0),
                self.workers - self._available.qsize(),
                self.workers,
            )
            raise TimeoutError(f"等待截图 worker 超过 {float(queue_timeout_seconds or 0):.1f}s") from None
        queue_wait = time.perf_counter() - queue_started
        trace: dict[str, Any] = {
            "event_id": event_id,
            "worker_id": slot.worker_id,
            "stage": "worker_prepare",
            "started": time.perf_counter(),
            "queue_wait": queue_wait,
        }
        try:
            capture_coro = self._capture_with_slot(
                slot=slot,
                trace=trace,
                dynamic_url=dynamic_url,
                comment_text=comment_text,
                output_path=output_path,
                credential_file=credential_file,
                comment_id=comment_id,
                comment_level=comment_level,
                root_comment_id=root_comment_id,
                timeout_ms=timeout_ms,
            )
            if execution_timeout_seconds is None:
                result = await capture_coro
            else:
                result = await asyncio.wait_for(
                    capture_coro,
                    timeout=max(0.001, float(execution_timeout_seconds)),
                )
            slot.completed_captures += 1
            if self.page_recycle_after and slot.completed_captures >= self.page_recycle_after:
                await self._close_slot(slot, close_context=False)
                slot.completed_captures = 0
                logger.info("评论截图页面定期回收: worker=%s", slot.worker_id)
            return result
        except asyncio.TimeoutError:
            logger.warning(
                "评论截图执行超时: event_id=%s worker=%s stage=%s timeout=%.2fs elapsed=%.2fs",
                event_id or "-",
                slot.worker_id,
                trace.get("stage", "unknown"),
                float(execution_timeout_seconds or 0),
                time.perf_counter() - trace["started"],
            )
            raise TimeoutError(f"截图执行超过 {float(execution_timeout_seconds or 0):.1f}s") from None
        except Exception:
            await self._close_slot(slot, close_context=False)
            raise
        finally:
            self._available.put_nowait(slot)

    async def render_fallback(
        self,
        commenter_name: str,
        comment_text: str,
        commented_at: str,
        output_path: str | Path,
        avatar_url: str = "",
        event_id: str = "",
        avatar_timeout_ms: int = 1500,
    ) -> Path:
        """Render a small API-only image without waiting for a page worker."""

        async with self._fallback_lock:
            await self._ensure_browser()
            output = Path(output_path)
            output.parent.mkdir(parents=True, exist_ok=True)
            context: Any | None = None
            page: Any | None = None
            started = time.perf_counter()
            try:
                context = await self._browser.new_context(
                    viewport={"width": FALLBACK_VIEWPORT_WIDTH, "height": FALLBACK_MIN_HEIGHT},
                    device_scale_factor=1,
                    locale="zh-CN",
                    extra_http_headers={"Referer": "https://www.bilibili.com/"},
                )
                page = await context.new_page()
                await page.set_content(
                    build_comment_fallback_html(
                        commenter_name=commenter_name,
                        comment_text=comment_text,
                        commented_at=commented_at,
                        avatar_url=avatar_url,
                    ),
                    wait_until="domcontentloaded",
                )
                if normalize_avatar_url(avatar_url):
                    with suppress(Exception):
                        await page.wait_for_function(
                            """() => {
                                const image = document.querySelector('.avatar img');
                                return !image || image.complete;
                            }""",
                            timeout=max(1, int(avatar_timeout_ms)),
                        )
                await page.locator(".comment").screenshot(path=str(output), animations="disabled")
                logger.warning(
                    "评论截图已降级为 API 提示图: event_id=%s path=%s elapsed=%.2fs",
                    event_id or "-",
                    output,
                    time.perf_counter() - started,
                )
                return output
            finally:
                if page is not None:
                    with suppress(Exception):
                        await page.close()
                if context is not None:
                    with suppress(Exception):
                        await context.close()

    async def _capture_with_slot(
        self,
        slot: _ScreenshotWorkerSlot,
        trace: dict[str, Any],
        dynamic_url: str,
        comment_text: str,
        output_path: str | Path,
        credential_file: str | Path,
        comment_id: str,
        comment_level: str,
        root_comment_id: str,
        timeout_ms: int,
    ) -> Path:
        try:
            await self._prepare_slot(slot)
            trace["stage"] = "credentials"
            credential_key = credential_cache_key(credential_file)
            if slot.credential_key != credential_key:
                await slot.context.clear_cookies()
                await slot.context.add_cookies(load_cookies(credential_file))
                slot.credential_key = credential_key
            return await capture_comment_screenshot_on_page(
                page=slot.page,
                dynamic_url=dynamic_url,
                comment_text=comment_text,
                output_path=output_path,
                comment_id=comment_id,
                comment_level=comment_level,
                root_comment_id=root_comment_id,
                timeout_ms=timeout_ms,
                trace=trace,
            )
        except asyncio.CancelledError:
            logger.warning(
                "评论截图任务被取消: event_id=%s worker=%s stage=%s elapsed=%.2fs",
                trace.get("event_id") or "-",
                slot.worker_id,
                trace.get("stage", "unknown"),
                time.perf_counter() - trace["started"],
            )
            await self._close_slot(slot, close_context=False)
            raise

    async def _ensure_browser(self) -> None:
        if self._closed:
            raise RuntimeError("评论截图浏览器池已关闭")
        if self._browser_connected():
            return

        async with self._start_lock:
            if self._closed:
                raise RuntimeError("评论截图浏览器池已关闭")
            if self._browser_connected():
                return

            await self._close_disconnected_runtime()
            from playwright.async_api import async_playwright

            started = time.perf_counter()
            self._playwright = await async_playwright().start()
            try:
                self._browser = await self._playwright.chromium.launch(headless=True)
            except Exception:
                with suppress(Exception):
                    await self._playwright.stop()
                self._playwright = None
                raise
            self._browser_generation += 1
            logger.info(
                "常驻 Chromium 已启动: generation=%s elapsed=%.2fs",
                self._browser_generation,
                time.perf_counter() - started,
            )

    def _browser_connected(self) -> bool:
        if self._browser is None:
            return False
        try:
            return bool(self._browser.is_connected())
        except Exception:
            return False

    async def _close_disconnected_runtime(self) -> None:
        for slot in self._slots:
            await self._close_slot(slot, close_context=True)
        if self._browser is not None:
            with suppress(Exception):
                await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            with suppress(Exception):
                await self._playwright.stop()
            self._playwright = None

    async def _prepare_slot(self, slot: _ScreenshotWorkerSlot) -> None:
        await self._ensure_browser()
        if (
            slot.browser_generation == self._browser_generation
            and slot.context is not None
            and slot.page is not None
            and not slot.page.is_closed()
        ):
            return

        same_context = slot.browser_generation == self._browser_generation and slot.context is not None
        await self._close_slot(slot, close_context=not same_context)
        if slot.context is None:
            slot.context = await self._browser.new_context(
                viewport={"width": self.viewport_width, "height": self.viewport_height},
                device_scale_factor=self.device_scale_factor,
                locale="zh-CN",
            )
            if self.block_media:
                await slot.context.route("**/*", self._route_request)
        slot.page = await slot.context.new_page()
        slot.browser_generation = self._browser_generation
        if not same_context:
            slot.completed_captures = 0
            slot.credential_key = ""
        logger.debug("评论截图 worker 页面就绪: worker=%s generation=%s", slot.worker_id, self._browser_generation)

    async def _close_slot(self, slot: _ScreenshotWorkerSlot, close_context: bool) -> None:
        page = slot.page
        slot.page = None
        if page is not None:
            with suppress(Exception):
                await page.close()
        if close_context:
            context = slot.context
            slot.context = None
            slot.browser_generation = -1
            slot.credential_key = ""
            if context is not None:
                if self.block_media:
                    with suppress(Exception):
                        await context.unroute_all(behavior="ignoreErrors")
                with suppress(Exception):
                    await context.close()

    @staticmethod
    async def _route_request(route: Any) -> None:
        try:
            if route.request.resource_type == "media":
                await route.abort()
                return
            await route.continue_()
        except Exception:
            logger.debug("截图页面请求在关闭期间结束", exc_info=True)


def build_comment_fallback_html(
    commenter_name: str,
    comment_text: str,
    commented_at: str,
    avatar_url: str = "",
) -> str:
    name = normalize_text(commenter_name) or "用户"
    text = normalize_text(comment_text) or "(评论内容为空)"
    timestamp = normalize_text(commented_at) or "时间未知"
    initial = next((char for char in name if not char.isspace()), "用")
    safe_avatar_url = normalize_avatar_url(avatar_url)
    avatar_image = ""
    if safe_avatar_url:
        avatar_image = (
            f'<img src="{html.escape(safe_avatar_url, quote=True)}" alt="" '
            'referrerpolicy="no-referrer" onerror="this.remove()">'
        )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <style>
    * {{ box-sizing: border-box; letter-spacing: 0; }}
    html, body {{
      margin: 0;
      width: {FALLBACK_VIEWPORT_WIDTH}px;
      min-height: {FALLBACK_MIN_HEIGHT}px;
      background: #fff;
      color: #18191c;
      font-family: {SCREENSHOT_FONT_FAMILY};
    }}
    .comment {{
      position: relative;
      width: {FALLBACK_VIEWPORT_WIDTH}px;
      min-height: {FALLBACK_MIN_HEIGHT}px;
      padding: 76px 80px 40px 176px;
      background: #fff;
    }}
    .avatar {{
      position: absolute;
      top: 52px;
      left: 50px;
      display: grid;
      place-items: center;
      width: 88px;
      height: 88px;
      overflow: hidden;
      border-radius: 50%;
      color: #fff;
      background: #fb7299;
      font-size: 34px;
    }}
    .avatar img {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      object-fit: cover;
      background: #fff;
    }}
    .name {{
      max-width: 650px;
      overflow: hidden;
      color: #fb7299;
      font-size: 25px;
      line-height: 1.4;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    .fallback {{
      position: absolute;
      top: 61px;
      right: 62px;
      padding: 6px 12px;
      border-radius: 7px;
      color: #9499a0;
      background: #f6f7f8;
      font-size: 15px;
    }}
    .text {{
      margin-top: 24px;
      font-size: 27px;
      line-height: 1.55;
      word-break: break-word;
    }}
    .time {{
      margin-top: 22px;
      color: #9499a0;
      font-size: 19px;
    }}
  </style>
</head>
<body>
  <main class="comment">
    <div class="avatar"><span>{html.escape(initial)}</span>{avatar_image}</div>
    <div class="name">{html.escape(name)}</div>
    <div class="fallback">截图超时 · API 数据</div>
    <div class="text">{html.escape(text)}</div>
    <div class="time">{html.escape(timestamp)}</div>
  </main>
</body>
</html>"""


def normalize_avatar_url(value: str) -> str:
    url = str(value or "").strip()
    if url.startswith("//"):
        url = f"https:{url}"
    elif url.startswith("http://"):
        url = f"https://{url[7:]}"
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return ""
    return url


def first_credential_file(credentials_dir: str | Path) -> Path:
    json_files = sorted(Path(credentials_dir).glob("*.json"))
    if not json_files:
        raise FileNotFoundError(f"凭据目录为空: {credentials_dir}")
    return json_files[0]


def load_cookies(credential_file: str | Path) -> list[dict[str, str]]:
    data = json.loads(Path(credential_file).read_text(encoding="utf-8"))
    cookies = data.get("cookies", {})
    result = []
    for name, value in cookies.items():
        if value is None:
            continue
        result.append(
            {
                "name": str(name),
                "value": str(value),
                "domain": ".bilibili.com",
                "path": "/",
            }
        )
    if not result:
        raise ValueError(f"凭据文件中没有可用 Cookie: {credential_file}")
    return result


def credential_cache_key(credential_file: str | Path) -> str:
    path = Path(credential_file).resolve()
    stat = path.stat()
    return f"{path}:{stat.st_mtime_ns}:{stat.st_size}"


async def capture_comment_screenshot(
    dynamic_url: str,
    comment_text: str,
    output_path: str | Path,
    credential_file: str | Path,
    comment_id: str = "",
    comment_level: str = "",
    root_comment_id: str = "",
    viewport_width: int = 1000,
    viewport_height: int = 1400,
    device_scale_factor: int = 2,
    timeout_ms: int = 20000,
) -> Path:
    """One-shot CLI-compatible capture; the monitor uses the persistent pool."""

    pool = CommentScreenshotBrowserPool(
        workers=1,
        viewport_width=viewport_width,
        viewport_height=viewport_height,
        device_scale_factor=device_scale_factor,
    )
    try:
        await pool.start()
        return await pool.capture(
            dynamic_url=dynamic_url,
            comment_text=comment_text,
            output_path=output_path,
            credential_file=credential_file,
            comment_id=comment_id,
            comment_level=comment_level,
            root_comment_id=root_comment_id,
            timeout_ms=timeout_ms,
            execution_timeout_seconds=max(timeout_ms / 1000 + 25, 30),
        )
    finally:
        await pool.close()


async def capture_comment_screenshot_on_page(
    page: Any,
    dynamic_url: str,
    comment_text: str,
    output_path: str | Path,
    comment_id: str = "",
    comment_level: str = "",
    root_comment_id: str = "",
    timeout_ms: int = 20000,
    trace: dict[str, Any] | None = None,
) -> Path:
    """Capture one comment using a warm, worker-owned Playwright page."""

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    text_probe = comment_text_probe(comment_text)
    trace = trace if trace is not None else {}
    trace.setdefault("started", time.perf_counter())
    timings: dict[str, float] = {}

    try:
        stage_started = time.perf_counter()
        trace["stage"] = "navigation"
        target_url = comment_url(dynamic_url)
        navigation_deadline = stage_started + max(1, timeout_ms) / 1000
        response = await page.goto(target_url, wait_until="commit", timeout=timeout_ms)
        trace["response_status"] = getattr(response, "status", "-") if response is not None else "-"
        trace["final_url"] = str(getattr(page, "url", "") or target_url)
        remaining_ms = max(1, int((navigation_deadline - time.perf_counter()) * 1000))
        await page.locator("body").wait_for(state="attached", timeout=remaining_ms)
        timings["navigation"] = time.perf_counter() - stage_started

        stage_started = time.perf_counter()
        trace["stage"] = "prepare"
        await apply_screenshot_styles(page)
        await prepare_comment_view(page)
        timings["prepare"] = time.perf_counter() - stage_started

        stage_started = time.perf_counter()
        trace["stage"] = "locate"
        element = await find_comment_element(
            page,
            text_probe,
            comment_id,
            comment_level=comment_level,
            root_comment_id=root_comment_id,
        )
        timings["locate"] = time.perf_counter() - stage_started
        if not element:
            if text_probe or comment_id:
                raise RuntimeError(f"未定位到目标评论: comment_id={comment_id or '-'} text={text_probe or '-'}")
            await page.screenshot(path=str(output), full_page=False)
            logger.warning("未定位到评论文本，已保存页面兜底截图: %s", output)
            return output

        stage_started = time.perf_counter()
        trace["stage"] = "screenshot"
        await screenshot_comment_container(page, element, output)
        timings["screenshot"] = time.perf_counter() - stage_started
        trace["stage"] = "done"
        logger.info(
            "评论截图成功: %s | event_id=%s worker=%s status=%s final_url=%s queue_wait=%.3fs navigation=%.2fs prepare=%.2fs locate=%.2fs screenshot=%.2fs total=%.2fs",
            output,
            trace.get("event_id") or "-",
            trace.get("worker_id") or "-",
            trace.get("response_status", "-"),
            trace.get("final_url") or "-",
            float(trace.get("queue_wait") or 0),
            timings.get("navigation", 0),
            timings.get("prepare", 0),
            timings.get("locate", 0),
            timings.get("screenshot", 0),
            time.perf_counter() - trace["started"],
        )
        return output
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        trace["final_url"] = str(getattr(page, "url", "") or trace.get("final_url") or "-")
        logger.warning(
            "评论截图阶段失败: event_id=%s worker=%s stage=%s status=%s final_url=%s elapsed=%.2fs error=%s",
            trace.get("event_id") or "-",
            trace.get("worker_id") or "-",
            trace.get("stage") or "unknown",
            trace.get("response_status", "-"),
            trace.get("final_url") or "-",
            time.perf_counter() - trace["started"],
            exc,
        )
        raise


async def prepare_comment_view(page: Any) -> None:
    await page.wait_for_timeout(2000)
    await hide_page_overlays(page)
    comment_tab = page.locator(".bili-tabs__nav__item", has_text="评论").first
    try:
        await comment_tab.click(timeout=1500)
    except Exception:
        pass

    for selector in [".comment-wrap", ".bili-comment-container", "bili-comments"]:
        try:
            await page.locator(selector).first.scroll_into_view_if_needed(timeout=1500)
            break
        except Exception:
            continue

    for _ in range(8):
        try:
            count = await page.locator(COMMENT_SELECTORS).count()
            if count:
                return
        except Exception:
            pass
        await page.mouse.wheel(0, 800)
        await page.wait_for_timeout(800)


async def find_comment_element(
    page: Any,
    text_probe: str,
    comment_id: str = "",
    comment_level: str = "",
    root_comment_id: str = "",
) -> Any | None:
    element = await find_loaded_comment_host(
        page,
        text_probe,
        comment_id,
        prefer_reply=comment_level == "sub",
    )
    if element and await usable_element(element):
        await center_element(page, element)
        return element

    if text_probe or comment_id:
        for attempt in range(8):
            clicked = 0
            if comment_level == "sub":
                root_host = None
                if root_comment_id:
                    root_host = await find_loaded_comment_host(page, "", root_comment_id, prefer_thread=True)
                clicked = await expand_loaded_comment_replies(page, root_host)
                if clicked:
                    await page.wait_for_timeout(600)

            element = await find_loaded_comment_host(
                page,
                text_probe,
                comment_id,
                prefer_reply=comment_level == "sub",
            )
            if element and await usable_element(element):
                await center_element(page, element)
                return element

            await page.mouse.wheel(0, 700 if attempt < 6 else -350)
            await page.wait_for_timeout(550)
        return None

    for selector in [
        "bili-comment-renderer#comment",
        "bili-comment-reply-renderer",
        "bili-comment-thread-renderer",
        ".comment-wrap",
        ".bili-comment-container",
    ]:
        try:
            locator = page.locator(selector).first
            await center_locator(locator, timeout=1500)
            handle = await locator.element_handle(timeout=1500)
            if await usable_element(handle):
                return handle
        except Exception:
            continue
    return None


async def find_loaded_comment_host(
    page: Any,
    text_probe: str,
    comment_id: str = "",
    prefer_thread: bool = False,
    prefer_reply: bool = False,
) -> Any | None:
    try:
        handle = await page.evaluate_handle(
            r"""
            ({ textProbe, commentId, preferThread, preferReply }) => {
              const normalize = value => String(value || '').replace(/\s+/g, ' ').trim();
              const targetText = normalize(textProbe);
              const targetId = String(commentId || '');
              const tags = preferThread
                ? ['bili-comment-thread-renderer', 'bili-comment-renderer', 'bili-comment-reply-renderer']
                : preferReply
                  ? ['bili-comment-reply-renderer', 'bili-comment-renderer', 'bili-comment-thread-renderer']
                  : ['bili-comment-renderer', 'bili-comment-thread-renderer', 'bili-comment-reply-renderer'];
              const hosts = new Map(tags.map(tag => [tag, []]));
              const seen = new Set();

              const walk = node => {
                if (!node || seen.has(node)) return;
                seen.add(node);
                if (node.nodeType === Node.ELEMENT_NODE) {
                  const tag = String(node.tagName || '').toLowerCase();
                  if (hosts.has(tag)) hosts.get(tag).push(node);
                  if (node.shadowRoot) walk(node.shadowRoot);
                }
                for (const child of node.childNodes || []) walk(child);
              };

              const deepValues = host => {
                const values = [];
                const stack = [host];
                const localSeen = new Set();
                while (stack.length) {
                  const node = stack.pop();
                  if (!node || localSeen.has(node)) continue;
                  localSeen.add(node);
                  if (node.nodeType === Node.TEXT_NODE) {
                    values.push(node.textContent || '');
                    continue;
                  }
                  if (node.nodeType === Node.ELEMENT_NODE) {
                    values.push(node.id || '');
                    for (const attr of node.attributes || []) values.push(attr.value || '');
                    for (const value of Object.values(node.dataset || {})) values.push(value || '');
                    for (const key of ['rpid', 'oid', 'id']) {
                      try { values.push(node[key] || ''); } catch (_) {}
                    }
                    if (node.shadowRoot) stack.push(node.shadowRoot);
                  }
                  for (const child of node.childNodes || []) stack.push(child);
                }
                return values;
              };

              const visible = element => {
                const rect = element.getBoundingClientRect();
                return rect.width >= 220 && rect.height >= 40;
              };

              walk(document);
              for (const tag of tags) {
                for (const host of hosts.get(tag)) {
                  if (!visible(host)) continue;
                  const values = deepValues(host);
                  if (targetId && values.some(value => String(value).includes(targetId))) return host;
                  if (targetText && normalize(values.join(' ')).includes(targetText)) return host;
                }
              }
              return null;
            }
            """,
            {
                "textProbe": text_probe,
                "commentId": comment_id,
                "preferThread": prefer_thread,
                "preferReply": prefer_reply,
            },
        )
        return handle.as_element()
    except Exception:
        logger.debug("页面内查找评论宿主失败", exc_info=True)
        return None


async def expand_loaded_comment_replies(page: Any, root_host: Any | None = None) -> int:
    try:
        return int(
            await page.evaluate(
                r"""
                ({ root, limit }) => {
                  const patterns = [/共\s*\d+\s*条回复/, /展开.*回复/, /更多回复/, /点击查看/];
                  const seen = new Set();
                  const candidates = [];
                  const scope = root || document;

                  const walk = node => {
                    if (!node || seen.has(node)) return;
                    seen.add(node);
                    if (node.nodeType === Node.ELEMENT_NODE) {
                      const text = String(node.innerText || node.textContent || '').replace(/\s+/g, ' ').trim();
                      if (text && patterns.some(pattern => pattern.test(text))) candidates.push(node);
                      if (node.shadowRoot) walk(node.shadowRoot);
                    }
                    for (const child of node.childNodes || []) walk(child);
                  };

                  const clickable = element => {
                    let current = element;
                    while (current && current !== scope) {
                      const tag = String(current.tagName || '').toLowerCase();
                      const role = current.getAttribute && current.getAttribute('role');
                      if (tag === 'button' || tag === 'a' || role === 'button' || current.onclick) return current;
                      const parent = current.parentElement;
                      if (parent) {
                        current = parent;
                        continue;
                      }
                      const rootNode = current.getRootNode && current.getRootNode();
                      current = rootNode && rootNode.host ? rootNode.host : null;
                    }
                    return element;
                  };

                  walk(scope);
                  let clicked = 0;
                  const clickedNodes = new Set();
                  for (const candidate of candidates) {
                    const target = clickable(candidate);
                    if (!target || clickedNodes.has(target)) continue;
                    const rect = target.getBoundingClientRect();
                    if (rect.width < 5 || rect.height < 5) continue;
                    clickedNodes.add(target);
                    target.click();
                    clicked += 1;
                    if (clicked >= limit) break;
                  }
                  return clicked;
                }
                """,
                {"root": root_host, "limit": 4},
            )
        )
    except Exception:
        logger.debug("页面内展开评论回复失败", exc_info=True)
        return 0


async def usable_element(element: Any | None) -> bool:
    if not element:
        return False
    box = await element.bounding_box()
    return bool(box and box.get("width", 0) >= 220 and box.get("height", 0) >= 40)


async def apply_screenshot_styles(page: Any) -> None:
    await page.add_style_tag(
        content=f"""
        html, body {{
          font-family: {SCREENSHOT_FONT_FAMILY} !important;
          overflow-x: hidden !important;
        }}
        """
    )
    await wait_for_fonts(page)


async def wait_for_fonts(page: Any) -> None:
    try:
        await page.evaluate(
            """
            async () => {
              if (document.fonts && document.fonts.ready) {
                await document.fonts.ready;
              }
            }
            """
        )
    except Exception:
        logger.debug("等待页面字体加载失败，继续截图", exc_info=True)


async def center_locator(locator: Any, timeout: int) -> None:
    await locator.evaluate(
        "(element) => element.scrollIntoView({ block: 'center', inline: 'nearest' })",
        timeout=timeout,
    )


async def hide_page_overlays(page: Any, target: Any | None = None) -> None:
    try:
        await page.mouse.move(4, 4)
    except Exception:
        pass

    script = """
    (target) => {
      const commentSelector = 'bili-comment-thread-renderer,bili-comment-renderer,bili-comment-reply-renderer';
      const isTargetOrAncestor = (element) => {
        if (!target || !element) return false;
        if (element === target || element.contains(target)) return true;
        let node = target;
        while (node) {
          if (node === element) return true;
          node = node.parentElement || (node.getRootNode && node.getRootNode().host) || null;
        }
        return false;
      };

      const hide = (element) => {
        if (!element || isTargetOrAncestor(element)) return;
        if (element.closest && element.closest(commentSelector)) return;
        element.style.setProperty('visibility', 'hidden', 'important');
        element.style.setProperty('pointer-events', 'none', 'important');
      };

      const explicitSelectors = [
        '.bili-dyn-sidebar',
        '.bili-dyn-my-info',
        '.bili-dyn-publishing',
        '.bili-dyn-home--member',
        '.bili-dyn-banner',
        '.bili-dyn-live-users',
        '.bili-header',
        '.mini-header',
        '.palette-button-wrap',
        '.right-entry',
        '.user-card',
        '.bili-user-card',
        '.bili-user-profile',
        '.bili-user-profile-view',
        '[class*="popover"]',
        '[class*="Popover"]',
        '[class*="tooltip"]',
        '[class*="Tooltip"]'
      ];
      for (const selector of explicitSelectors) {
        for (const element of document.querySelectorAll(selector)) hide(element);
      }

      for (const element of document.querySelectorAll('body *')) {
        if (isTargetOrAncestor(element)) continue;
        const style = getComputedStyle(element);
        if (!['fixed', 'sticky', 'absolute'].includes(style.position)) continue;
        const rect = element.getBoundingClientRect();
        const zIndex = Number.parseInt(style.zIndex || '0', 10) || 0;
        const overlaySized = rect.width >= 90 && rect.height >= 40;
        const overlayPositioned = style.position === 'fixed' || style.position === 'sticky' || zIndex >= 10;
        if (overlaySized && overlayPositioned) hide(element);
      }
    }
    """

    try:
        await page.evaluate(script, target)
    except Exception:
        logger.debug("隐藏截图遮挡层失败，继续截图", exc_info=True)


async def screenshot_comment_container(page: Any, element: Any, output: Path) -> None:
    await center_element(page, element)
    await hide_page_overlays(page, element)
    await wait_for_fonts(page)
    await wait_for_element_images(element)

    box = await element.bounding_box()
    if box:
        logger.debug(
            "评论组件截图区域: x=%.1f y=%.1f width=%.1f height=%.1f",
            box["x"],
            box["y"],
            box["width"],
            box["height"],
        )
        viewport = page.viewport_size or {}
        viewport_width = float(viewport.get("width") or 1000)
        viewport_height = float(viewport.get("height") or 1400)
        tag_name = await element_tag_name(element)
        padding_x = 6 if tag_name == "bili-comment-reply-renderer" else 8
        padding_y = 0 if tag_name == "bili-comment-reply-renderer" else 8
        x = max(0, float(box["x"]) - padding_x)
        y = max(0, float(box["y"]) - padding_y)
        width = min(float(box["width"]) + padding_x * 2, 860, viewport_width - x)
        height = min(float(box["height"]) + padding_y * 2, viewport_height - y)
        if width >= 220 and height >= 40:
            await page.screenshot(
                path=str(output),
                clip={"x": x, "y": y, "width": width, "height": height},
                animations="disabled",
            )
            return

    await element.screenshot(path=str(output), animations="disabled")


async def wait_for_element_images(element: Any) -> None:
    try:
        await element.evaluate(
            """
            async (host) => {
              const images = [];
              const walk = (node) => {
                if (!node) return;
                if (node.nodeType === Node.ELEMENT_NODE) {
                  const element = node;
                  if (element.tagName === 'IMG') images.push(element);
                  if (element.shadowRoot) walk(element.shadowRoot);
                }
                for (const child of node.childNodes || []) walk(child);
              };
              walk(host);

              await Promise.all(images.map((image) => new Promise((resolve) => {
                if (image.complete && image.naturalWidth > 0) {
                  resolve();
                  return;
                }
                const finish = () => resolve();
                image.addEventListener('load', finish, { once: true });
                image.addEventListener('error', finish, { once: true });
                setTimeout(finish, 3000);
              })));
            }
            """
        )
    except Exception:
        logger.debug("等待评论图片加载失败，继续截图", exc_info=True)


async def element_tag_name(element: Any) -> str:
    try:
        return str(await element.evaluate("(node) => String(node.tagName || '').toLowerCase()"))
    except Exception:
        return ""


async def center_element(page: Any, element: Any) -> None:
    try:
        await element.evaluate("(node) => node.scrollIntoView({ block: 'center', inline: 'nearest' })")
        await page.evaluate("() => window.scrollTo(0, window.scrollY)")
        await page.wait_for_timeout(500)
    except Exception:
        logger.debug("评论组件居中失败，继续截图", exc_info=True)


def comment_url(dynamic_url: str) -> str:
    if "comment_on=1" in dynamic_url:
        return dynamic_url
    separator = "&" if "?" in dynamic_url else "?"
    return f"{dynamic_url}{separator}comment_on=1"


def screenshot_path_for_event(screenshot_dir: str | Path, event_id: str) -> Path:
    safe_name = re.sub(r"[^0-9A-Za-z_.-]+", "_", event_id).strip("_")
    return Path(screenshot_dir) / f"{safe_name}.png"


def normalize_text(text: str) -> str:
    return " ".join(str(text).split())


def comment_text_probe(text: str, limit: int = 32) -> str:
    normalized = normalize_text(text)
    without_emotes = normalize_text(re.sub(r"\[[^\]]+\]", "", normalized))
    probe = without_emotes or normalized
    return probe[:limit]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="截取 B 站动态评论截图")
    parser.add_argument("dynamic_url")
    parser.add_argument("--comment", default="", help="用于定位评论的文本片段")
    parser.add_argument("--comment-id", default="", help="评论 rpid，用于辅助定位")
    parser.add_argument("--comment-level", default="", help="评论层级: root 或 sub")
    parser.add_argument("--root-comment-id", default="", help="子评论所属根评论 rpid")
    parser.add_argument("--credential", required=True, help="B站凭据 JSON 文件")
    parser.add_argument("--out", required=True, help="输出图片路径")
    return parser.parse_args()


async def async_main() -> None:
    args = parse_args()
    await capture_comment_screenshot(
        args.dynamic_url,
        args.comment,
        args.out,
        args.credential,
        comment_id=args.comment_id,
        comment_level=args.comment_level,
        root_comment_id=args.root_comment_id,
    )


if __name__ == "__main__":
    asyncio.run(async_main())
