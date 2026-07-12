from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)

SCREENSHOT_FONT_FAMILY = (
    '"Noto Sans CJK SC", "Noto Sans SC", "Microsoft YaHei", '
    '"PingFang SC", "WenQuanYi Zen Hei", sans-serif'
)

COMMENT_SELECTORS = "bili-comment-thread-renderer, bili-comment-renderer, bili-comment-reply-renderer"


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
    comment_id: str = "",
    comment_level: str = "",
    viewport_width: int = 1000,
    viewport_height: int = 1400,
    device_scale_factor: int = 2,
    timeout_ms: int = 20000,
) -> Path:
    """Capture the matched Bilibili comment container, not just the text node."""

    from playwright.async_api import async_playwright

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    text_probe = comment_text_probe(comment_text)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            context = await browser.new_context(
                viewport={"width": viewport_width, "height": viewport_height},
                device_scale_factor=device_scale_factor,
                locale="zh-CN",
            )
            await context.add_cookies(load_cookies(credential_file))
            page = await context.new_page()

            await page.goto(comment_url(dynamic_url), wait_until="domcontentloaded", timeout=timeout_ms)
            await apply_screenshot_styles(page)
            await prepare_comment_view(page)

            element = await find_comment_element(page, text_probe, comment_id, comment_level=comment_level)
            if element:
                await screenshot_comment_container(page, element, output)
                logger.info("评论截图成功: %s", output)
            else:
                if text_probe or comment_id:
                    raise RuntimeError(f"未定位到目标评论: comment_id={comment_id or '-'} text={text_probe or '-'}")
                await page.screenshot(path=str(output), full_page=False)
                logger.warning("未定位到评论文本，已保存页面兜底截图: %s", output)
        finally:
            await browser.close()

    return output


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


async def find_comment_element(page: Any, text_probe: str, comment_id: str = "", comment_level: str = "") -> Any | None:
    selectors = [
        "bili-comment-renderer#comment",
        "bili-comment-reply-renderer",
        "bili-comment-thread-renderer",
    ]

    if comment_level == "sub" and (text_probe or comment_id):
        element = await find_comment_element_after_expansion(page, text_probe, comment_id, selectors, comment_level=comment_level)
        if element:
            return element

    if comment_id:
        for selector in selectors:
            element = await find_css_container_by_comment_id(page, selector, comment_id)
            if element:
                return element

    if text_probe:
        for selector in selectors:
            element = await find_css_container_by_text(page, selector, text_probe)
            if element:
                return element

    if text_probe or comment_id:
        element = await find_comment_element_after_expansion(page, text_probe, comment_id, selectors, comment_level=comment_level)
        if element:
            return element

    if text_probe or comment_id:
        return None

    for selector in selectors + [".comment-wrap", ".bili-comment-container"]:
        try:
            locator = page.locator(selector).first
            await center_locator(locator, timeout=1500)
            handle = await locator.element_handle(timeout=1500)
            if await usable_element(handle):
                return handle
        except Exception:
            continue
    return None


async def find_comment_element_after_expansion(
    page: Any,
    text_probe: str,
    comment_id: str,
    selectors: list[str],
    comment_level: str = "",
) -> Any | None:
    for attempt in range(10):
        if attempt == 0 and comment_level == "sub":
            clicked = await expand_comment_replies(page, text_probe)
            if clicked:
                await page.wait_for_timeout(700)

        if text_probe:
            search_rounds = 2 if comment_level == "sub" else 4
            element = await find_visible_comment_host_by_text(page, text_probe, max_rounds=search_rounds)
            if element:
                return element

        if comment_id and (comment_level != "sub" or not text_probe):
            for selector in selectors:
                element = await find_css_container_by_comment_id(page, selector, comment_id)
                if element:
                    return element

        clicked = await expand_comment_replies(page, text_probe)
        if clicked:
            await page.wait_for_timeout(900)
        else:
            scroll_delta = 600 if attempt < 6 or comment_level == "sub" else -350
            await page.mouse.wheel(0, scroll_delta)
            await page.wait_for_timeout(700)
    return None


async def find_visible_comment_host_by_text(page: Any, text_probe: str, max_rounds: int = 4) -> Any | None:
    if not text_probe:
        return None

    locator = page.get_by_text(text_probe, exact=False)
    for _ in range(max(1, max_rounds)):
        try:
            count = min(await locator.count(), 20)
        except Exception:
            count = 0

        for index in range(count):
            try:
                candidate = locator.nth(index)
                handle = await candidate.element_handle(timeout=900)
                host = await nearest_comment_host(handle)
                if host and await usable_element(host):
                    await center_element(page, host)
                    return host
            except Exception:
                continue

        await page.mouse.wheel(0, 500)
        await page.wait_for_timeout(700)
    return None


async def nearest_comment_host(element: Any | None) -> Any | None:
    if not element:
        return None
    try:
        host_handle = await element.evaluate_handle(
            """
            (node) => {
              const composedParent = (element) => {
                if (!element) return null;
                if (element.parentElement) return element.parentElement;
                const root = element.getRootNode && element.getRootNode();
                return root && root.host ? root.host : null;
              };

              let current = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
              while (current) {
                const tag = String(current.tagName || '').toLowerCase();
                if (
                  tag === 'bili-comment-reply-renderer' ||
                  tag === 'bili-comment-renderer' ||
                  tag === 'bili-comment-thread-renderer'
                ) {
                  return current;
                }
                current = composedParent(current);
              }
              return null;
            }
            """
        )
        return host_handle.as_element()
    except Exception:
        logger.debug("查找评论宿主容器失败", exc_info=True)
        return None


async def expand_comment_replies(page: Any, text_probe: str = "") -> int:
    patterns = [
        re.compile(r"共\s*\d+\s*条回复"),
        re.compile(r"展开.*回复"),
        re.compile(r"更多回复"),
        re.compile(r"点击查看"),
    ]
    clicked = 0
    for pattern in patterns:
        locator = page.get_by_text(pattern, exact=False)
        try:
            count = min(await locator.count(), 12)
        except Exception:
            count = 0

        for index in range(count):
            try:
                candidate = locator.nth(index)
                label = normalize_text(await candidate.inner_text(timeout=500))
                if text_probe and text_probe in label:
                    continue
                box = await candidate.bounding_box(timeout=500)
                if not box or box.get("width", 0) < 5 or box.get("height", 0) < 5:
                    continue
                await candidate.click(timeout=900)
                clicked += 1
                await page.wait_for_timeout(500)
            except Exception:
                continue
    return clicked


async def find_css_container_by_text(page: Any, selector: str, text_probe: str) -> Any | None:
    locator = page.locator(selector).filter(has_text=text_probe).first
    for _ in range(8):
        try:
            await center_locator(locator, timeout=1200)
            handle = await locator.element_handle(timeout=1200)
            if await usable_element(handle):
                return handle
        except Exception:
            await page.mouse.wheel(0, 800)
            await page.wait_for_timeout(700)
    return None


async def find_css_container_by_comment_id(page: Any, selector: str, comment_id: str) -> Any | None:
    if not comment_id:
        return None
    locator = page.locator(selector)
    for _ in range(8):
        try:
            count = await locator.count()
        except Exception:
            count = 0

        for index in range(count):
            try:
                candidate = locator.nth(index)
                handle = await candidate.element_handle(timeout=1200)
                if not await usable_element(handle):
                    continue
                matched = await handle.evaluate(
                    """
                    (host, commentId) => {
                      const stack = [host];
                      const seen = new Set();
                      const includesId = value => String(value || '').includes(commentId);

                      while (stack.length) {
                        const node = stack.pop();
                        if (!node || seen.has(node)) continue;
                        seen.add(node);

                        if (node.nodeType === Node.TEXT_NODE) {
                          if (includesId(node.textContent)) return true;
                          continue;
                        }

                        if (node.nodeType !== Node.ELEMENT_NODE && !(node instanceof ShadowRoot)) {
                          continue;
                        }

                        if (node.nodeType === Node.ELEMENT_NODE) {
                          const element = node;
                          if (includesId(element.id)) return true;
                          for (const attr of element.attributes || []) {
                            if (includesId(attr.name) || includesId(attr.value)) return true;
                          }
                          for (const value of Object.values(element.dataset || {})) {
                            if (includesId(value)) return true;
                          }
                          for (const key of ['rpid', 'oid', 'id']) {
                            try {
                              if (includesId(element[key])) return true;
                            } catch (_) {}
                          }
                          if (element.shadowRoot) stack.push(element.shadowRoot);
                        }

                        for (const child of node.childNodes || []) {
                          stack.push(child);
                        }
                      }
                      return false;
                    }
                    """,
                    str(comment_id),
                )
                if matched:
                    await center_locator(candidate, timeout=1200)
                    return handle
            except Exception:
                continue

        await page.mouse.wheel(0, 800)
        await page.wait_for_timeout(700)
    return None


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
    )


if __name__ == "__main__":
    asyncio.run(async_main())
