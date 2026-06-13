from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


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


async def capture_comment_screenshot(
    dynamic_url: str,
    comment_text: str,
    output_path: str | Path,
    credential_file: str | Path,
    viewport_width: int = 1000,
    viewport_height: int = 1400,
    device_scale_factor: int = 2,
    timeout_ms: int = 20000,
) -> Path:
    """Capture the matched comment block if possible, otherwise capture the current page."""

    from playwright.async_api import async_playwright

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    text_probe = normalize_text(comment_text)[:40]

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": viewport_width, "height": viewport_height},
            device_scale_factor=device_scale_factor,
        )
        await context.add_cookies(load_cookies(credential_file))
        page = await context.new_page()

        try:
            await page.goto(dynamic_url, wait_until="networkidle", timeout=timeout_ms)
        except Exception:
            await page.goto(dynamic_url, wait_until="domcontentloaded", timeout=timeout_ms)

        await page.wait_for_timeout(1500)

        element = await find_comment_element(page, text_probe)
        if element:
            await element.screenshot(path=str(output))
            logger.info("评论截图成功: %s", output)
        else:
            await page.screenshot(path=str(output), full_page=False)
            logger.warning("未定位到评论文本，已保存页面兜底截图: %s", output)

        await browser.close()

    return output


async def find_comment_element(page: Any, text_probe: str) -> Any | None:
    if text_probe:
        for _ in range(6):
            locator = page.get_by_text(text_probe, exact=False).first
            try:
                await locator.scroll_into_view_if_needed(timeout=1500)
                handle = await locator.element_handle(timeout=1500)
                if handle:
                    container = await handle.evaluate_handle(
                        """
                        node => node.closest(
                          '.reply-item, .comment-item, .bili-comment, .list-item, .reply-card, .sub-reply-item'
                        ) || node
                        """
                    )
                    element = container.as_element()
                    return element or handle
            except Exception:
                await page.mouse.wheel(0, 900)
                await page.wait_for_timeout(800)

    for selector in [".reply-item", ".comment-item", ".bili-comment", ".bili-dyn-item__main", ".opus-module-content"]:
        try:
            element = await page.query_selector(selector)
            if element:
                return element
        except Exception:
            continue
    return None


def screenshot_path_for_event(screenshot_dir: str | Path, event_id: str) -> Path:
    safe_name = re.sub(r"[^0-9A-Za-z_.-]+", "_", event_id).strip("_")
    return Path(screenshot_dir) / f"{safe_name}.png"


def normalize_text(text: str) -> str:
    return " ".join(str(text).split())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="截取 B 站动态评论截图")
    parser.add_argument("dynamic_url")
    parser.add_argument("--comment", default="", help="用于定位评论的文本片段")
    parser.add_argument("--credential", required=True, help="B站凭据 JSON 文件")
    parser.add_argument("--out", required=True, help="输出图片路径")
    return parser.parse_args()


async def async_main() -> None:
    args = parse_args()
    await capture_comment_screenshot(args.dynamic_url, args.comment, args.out, args.credential)


if __name__ == "__main__":
    asyncio.run(async_main())
