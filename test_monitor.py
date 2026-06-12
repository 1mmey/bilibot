#!/usr/bin/env python3
"""
快速测试脚本 - 验证配置和环境
"""
import sys
import asyncio
from pathlib import Path

# 添加路径
sys.path.insert(0, str(Path(__file__).parent / "bilibili-api"))

def test_imports():
    """测试依赖导入"""
    print("1. 测试依赖导入...")
    try:
        import aiohttp
        print("   ✓ aiohttp")
    except ImportError:
        print("   ✗ aiohttp 未安装: pip install aiohttp")
        return False

    try:
        from bilibili_api import Credential, dynamic, comment
        print("   ✓ bilibili-api")
    except ImportError:
        print("   ✗ bilibili-api 未安装")
        return False

    return True

def test_credentials():
    """测试凭据文件"""
    print("\n2. 测试凭据文件...")
    creds_dir = Path("credentials")

    if not creds_dir.exists():
        print("   ✗ credentials/ 目录不存在")
        return False

    json_files = list(creds_dir.glob("*.json"))
    if not json_files:
        print("   ✗ 未找到凭据文件")
        return False

    print(f"   ✓ 找到 {len(json_files)} 个凭据文件:")
    for f in json_files:
        print(f"     - {f.name}")

    return True

def test_config():
    """测试配置文件"""
    print("\n3. 测试配置文件...")
    sys.path.insert(0, "src")

    try:
        from config import (
            TOPIC_ID, TARGET_UIDS, CHECK_INTERVAL, REQUEST_DELAY,
            USE_MULTI_CREDENTIAL, ENABLE_GOTIFY, GOTIFY_URL
        )
        print(f"   ✓ 话题ID: {TOPIC_ID}")
        print(f"   ✓ 目标UID: {TARGET_UIDS}")
        print(f"   ✓ 检查间隔: {CHECK_INTERVAL}秒")
        print(f"   ✓ 请求延迟: {REQUEST_DELAY}秒")
        print(f"   ✓ 多账号轮询: {'启用' if USE_MULTI_CREDENTIAL else '禁用'}")
        print(f"   ✓ Gotify推送: {'启用' if ENABLE_GOTIFY else '禁用'}")
        if ENABLE_GOTIFY:
            print(f"     URL: {GOTIFY_URL}")
        return True
    except Exception as e:
        print(f"   ✗ 配置文件错误: {e}")
        return False

async def test_api_connection():
    """测试API连接"""
    print("\n4. 测试B站API连接...")
    sys.path.insert(0, str(Path(__file__).parent / "bilibili-api"))

    try:
        from bilibili_api.utils.network import Api

        api_data = {
            "url": "https://api.bilibili.com/x/web-interface/nav",
            "method": "GET",
            "verify": False,
        }
        result = await Api(**api_data).result
        if "code" in result and result["code"] == 0:
            print("   ✓ API连接正常")
            return True
        else:
            print(f"   ✗ API返回异常: {result}")
            return False
    except Exception as e:
        print(f"   ✗ API连接失败: {e}")
        return False

async def test_gotify():
    """测试Gotify连接"""
    print("\n5. 测试Gotify推送...")
    sys.path.insert(0, "src")

    try:
        from config import ENABLE_GOTIFY, GOTIFY_URL, GOTIFY_TOKEN

        if not ENABLE_GOTIFY:
            print("   ⊘ Gotify未启用")
            return True

        import aiohttp

        data = {"title": "测试", "message": "B站监控测试消息", "priority": 5}
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{GOTIFY_URL}/message",
                params={"token": GOTIFY_TOKEN},
                json=data,
                timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                if resp.status == 200:
                    print("   ✓ Gotify推送成功")
                    return True
                else:
                    print(f"   ✗ Gotify推送失败: HTTP {resp.status}")
                    return False
    except Exception as e:
        print(f"   ✗ Gotify测试失败: {e}")
        return False

async def main():
    """主测试流程"""
    print("=" * 60)
    print("B站监控系统 - 环境测试")
    print("=" * 60)

    results = []

    # 同步测试
    results.append(test_imports())
    results.append(test_credentials())
    results.append(test_config())

    # 异步测试
    results.append(await test_api_connection())
    results.append(await test_gotify())

    print("\n" + "=" * 60)
    if all(results):
        print("✓ 所有测试通过！可以运行监控脚本")
        print("\n运行命令:")
        print("  cd src && python monitor-topic-user.py")
    else:
        print("✗ 部分测试失败，请检查配置")
    print("=" * 60)

if __name__ == "__main__":
    asyncio.run(main())
