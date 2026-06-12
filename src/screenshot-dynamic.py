"""
B站动态截图功能 - 使用 Playwright + 登录凭据
需要安装: pip install playwright
然后运行: playwright install chromium
"""
import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright

def load_cookies():
    """从凭据文件加载cookies"""
    cred_file = Path("../credentials/bilibili_credential.json")
    data = json.loads(cred_file.read_text(encoding="utf-8"))
    cookies_dict = data.get("cookies", {})

    # 转换为 Playwright cookies 格式
    cookies = []
    for name, value in cookies_dict.items():
        cookies.append({
            "name": name,
            "value": str(value),
            "domain": ".bilibili.com",
            "path": "/"
        })
    return cookies

async def screenshot_dynamic(dynamic_url: str, output_path: str = "dynamic.png"):
    """
    截取B站动态页面为图片

    Args:
        dynamic_url: 动态URL，如 https://t.bilibili.com/1212590007797153795
        output_path: 输出图片路径
    """
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            viewport={'width': 800, 'height': 1200},
            device_scale_factor=2  # 提高截图质量
        )

        # 添加 cookies
        cookies = load_cookies()
        await context.add_cookies(cookies)

        page = await context.new_page()

        # 访问动态页面
        await page.goto(dynamic_url, wait_until='networkidle')

        # 等待动态内容加载
        await asyncio.sleep(3)

        # 尝试定位动态卡片元素
        card_selectors = [
            '.bili-dyn-item__main',  # 动态主体
            '.opus-module-content',  # 图文动态
            '.card',                 # 通用卡片
            '#app > div'             # 兜底方案
        ]

        card_element = None
        for selector in card_selectors:
            try:
                card_element = await page.query_selector(selector)
                if card_element:
                    print(f"使用选择器: {selector}")
                    break
            except:
                continue

        if card_element:
            # 截取动态卡片
            await card_element.screenshot(path=output_path)
            print(f"截图已保存: {output_path}")
        else:
            # 如果找不到卡片，截取可见区域
            print("未找到动态卡片，截取可见区域")
            await page.screenshot(path=output_path, full_page=False)

        await browser.close()

# 使用示例
if __name__ == "__main__":
    asyncio.run(screenshot_dynamic(
        "https://t.bilibili.com/1212590007797153795",
        "dynamic_screenshot.png"
    ))
