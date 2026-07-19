from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import screenshot_dynamic


class FakePage:
    def __init__(self, page_id: int):
        self.page_id = page_id
        self.closed = False
        self.html = ""

    def is_closed(self) -> bool:
        return self.closed

    async def close(self) -> None:
        self.closed = True

    async def set_content(self, html, wait_until=None) -> None:
        self.html = html

    async def wait_for_function(self, expression, timeout=None) -> None:
        return None

    async def screenshot(self, path, **kwargs) -> None:
        Path(path).write_bytes(b"png")

    def locator(self, selector):
        assert selector == ".comment"
        return FakeLocator()


class FakeLocator:
    async def screenshot(self, path, **kwargs) -> None:
        Path(path).write_bytes(b"png")


class FakeContext:
    def __init__(self):
        self.pages: list[FakePage] = []
        self.closed = False
        self.routes = []
        self.clear_cookie_calls = 0
        self.cookies = []

    async def route(self, pattern, handler) -> None:
        self.routes.append((pattern, handler))

    async def new_page(self) -> FakePage:
        page = FakePage(len(self.pages) + 1)
        self.pages.append(page)
        return page

    async def clear_cookies(self) -> None:
        self.clear_cookie_calls += 1

    async def add_cookies(self, cookies) -> None:
        self.cookies.append(cookies)

    async def close(self) -> None:
        self.closed = True


class FakeBrowser:
    def __init__(self):
        self.contexts: list[FakeContext] = []
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected

    async def new_context(self, **kwargs) -> FakeContext:
        context = FakeContext()
        self.contexts.append(context)
        return context

    async def close(self) -> None:
        self.connected = False


def make_pool(workers: int = 1) -> tuple[screenshot_dynamic.CommentScreenshotBrowserPool, FakeBrowser]:
    pool = screenshot_dynamic.CommentScreenshotBrowserPool(workers=workers)
    browser = FakeBrowser()
    pool._browser = browser
    pool._browser_generation = 1
    return pool, browser


def write_credential(path: Path) -> Path:
    path.write_text(json.dumps({"cookies": {"SESSDATA": "test"}}), encoding="utf-8")
    return path


def test_pool_reuses_context_and_page_between_captures(tmp_path, monkeypatch) -> None:
    async def run() -> None:
        pool, browser = make_pool()
        pages = []

        async def fake_capture(page, output_path, **kwargs):
            pages.append(page)
            return Path(output_path)

        monkeypatch.setattr(screenshot_dynamic, "capture_comment_screenshot_on_page", fake_capture)
        credential = write_credential(tmp_path / "credential.json")

        for index in range(2):
            await pool.capture(
                dynamic_url=f"https://t.bilibili.com/{index}",
                comment_text="hello",
                output_path=tmp_path / f"{index}.png",
                credential_file=credential,
            )

        assert len(browser.contexts) == 1
        assert len(browser.contexts[0].pages) == 1
        assert pages[0] is pages[1]
        assert browser.contexts[0].clear_cookie_calls == 1
        await pool.close()

    asyncio.run(run())


def test_pool_queue_timeout_is_separate_from_execution_timeout(tmp_path, monkeypatch) -> None:
    async def run() -> None:
        pool, _ = make_pool()
        credential = write_credential(tmp_path / "credential.json")
        held_slot = await pool._available.get()
        try:
            with pytest.raises(TimeoutError, match="等待截图 worker"):
                await pool.capture(
                    dynamic_url="https://t.bilibili.com/1",
                    comment_text="hello",
                    output_path=tmp_path / "result.png",
                    credential_file=credential,
                    queue_timeout_seconds=0.01,
                    execution_timeout_seconds=10,
                )
        finally:
            pool._available.put_nowait(held_slot)
            await pool.close()

    asyncio.run(run())


def test_execution_timeout_recycles_only_worker_page(tmp_path, monkeypatch) -> None:
    async def run() -> None:
        pool, browser = make_pool()
        credential = write_credential(tmp_path / "credential.json")

        async def slow_capture(**kwargs):
            await asyncio.sleep(60)
            return Path(kwargs["output_path"])

        monkeypatch.setattr(screenshot_dynamic, "capture_comment_screenshot_on_page", slow_capture)
        with pytest.raises(TimeoutError, match="截图执行"):
            await pool.capture(
                dynamic_url="https://t.bilibili.com/1",
                comment_text="hello",
                output_path=tmp_path / "slow.png",
                credential_file=credential,
                execution_timeout_seconds=0.01,
            )

        context = browser.contexts[0]
        assert context.pages[0].closed is True

        async def fast_capture(page, output_path, **kwargs):
            return Path(output_path)

        monkeypatch.setattr(screenshot_dynamic, "capture_comment_screenshot_on_page", fast_capture)
        await pool.capture(
            dynamic_url="https://t.bilibili.com/2",
            comment_text="hello",
            output_path=tmp_path / "fast.png",
            credential_file=credential,
            execution_timeout_seconds=1,
        )

        assert len(browser.contexts) == 1
        assert len(context.pages) == 2
        assert context.pages[1].closed is False
        await pool.close()

    asyncio.run(run())


def test_fallback_render_uses_dedicated_context_and_escapes_api_text(tmp_path) -> None:
    async def run() -> None:
        pool, browser = make_pool()
        held_slot = await pool._available.get()
        try:
            output = await pool.render_fallback(
                commenter_name='<script>alert("name")</script>',
                comment_text="<b>hello</b>",
                commented_at="2026-07-20 01:02:03",
                avatar_url="https://i0.hdslb.com/avatar.png",
                output_path=tmp_path / "fallback.png",
                event_id="fallback-event",
            )
        finally:
            pool._available.put_nowait(held_slot)

        assert output.read_bytes() == b"png"
        assert len(browser.contexts) == 1
        context = browser.contexts[0]
        assert context.closed is True
        assert "&lt;script&gt;" in context.pages[0].html
        assert "&lt;b&gt;hello&lt;/b&gt;" in context.pages[0].html
        assert 'src="https://i0.hdslb.com/avatar.png"' in context.pages[0].html
        assert "-webkit-line-clamp" not in context.pages[0].html
        assert "min-height: 306px" in context.pages[0].html
        await pool.close()

    asyncio.run(run())
