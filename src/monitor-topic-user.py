"""
B站话题动态监控脚本 - 监控指定用户在话题下的互动行为
支持多目标用户监控、日志记录、双账号轮询、Gotify推送
"""
import asyncio
import json
import logging
import time
from pathlib import Path
from bilibili_api import Credential, dynamic, comment
from bilibili_api.utils.network import Api
from bilibili_api.exceptions import ResponseCodeException

try:
    from config import *
except ImportError:
    # 兼容直接运行
    TOPIC_ID = 66066
    TARGET_UIDS = [266679392]
    CHECK_INTERVAL = 60
    REQUEST_DELAY = 2
    DYNAMIC_LIMIT = 20
    USE_MULTI_CREDENTIAL = True
    LOG_FILE = "../logs/monitor_log.txt"
    CREDENTIALS_DIR = "../credentials"
    ENABLE_GOTIFY = False
    GOTIFY_URL = "http://localhost:8008"
    GOTIFY_TOKEN = ""
    GOTIFY_PRIORITY = 5

# 配置日志
Path(LOG_FILE).parent.mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    handlers=[
        logging.FileHandler(LOG_FILE, encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

class CredentialManager:
    """凭据管理器 - 支持多账号轮询"""
    def __init__(self, creds_dir: str):
        self.creds_dir = Path(creds_dir)
        self.credentials = []
        self.current_index = 0
        self.load_all_credentials()

    def load_all_credentials(self):
        """加载所有凭据文件"""
        if not self.creds_dir.exists():
            raise FileNotFoundError(f"凭据目录不存在: {self.creds_dir}")

        json_files = sorted(self.creds_dir.glob("*.json"))
        if not json_files:
            raise FileNotFoundError(f"凭据目录为空: {self.creds_dir}")

        for cred_file in json_files:
            try:
                data = json.loads(cred_file.read_text(encoding="utf-8"))
                cookies = data.get("cookies", {})
                cred = Credential(
                    sessdata=cookies.get("SESSDATA") or data.get("sessdata"),
                    bili_jct=cookies.get("bili_jct") or data.get("bili_jct"),
                    buvid3=cookies.get("buvid3") or data.get("buvid3"),
                    dedeuserid=cookies.get("DedeUserID") or data.get("dedeuserid"),
                    ac_time_value=cookies.get("ac_time_value") or data.get("ac_time_value"),
                )
                self.credentials.append({"file": cred_file.name, "cred": cred, "use_count": 0})
                logger.info(f"已加载凭据: {cred_file.name}")
            except Exception as e:
                logger.warning(f"加载凭据失败 {cred_file.name}: {e}")

        if not self.credentials:
            raise RuntimeError("没有有效的凭据文件")

    def get_credential(self):
        """获取下一个凭据（轮询）"""
        if not USE_MULTI_CREDENTIAL or len(self.credentials) == 1:
            cred_info = self.credentials[0]
        else:
            cred_info = self.credentials[self.current_index]
            self.current_index = (self.current_index + 1) % len(self.credentials)

        cred_info["use_count"] += 1
        return cred_info["cred"], cred_info["file"]

    def get_stats(self):
        """获取使用统计"""
        return [(c["file"], c["use_count"]) for c in self.credentials]

async def send_gotify(title: str, message: str, priority: int = GOTIFY_PRIORITY):
    """发送Gotify通知"""
    if not ENABLE_GOTIFY or not GOTIFY_TOKEN:
        return

    try:
        import aiohttp
        data = {
            "title": title,
            "message": message,
            "priority": priority
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{GOTIFY_URL}/message",
                params={"token": GOTIFY_TOKEN},
                json=data,
                timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                if resp.status != 200:
                    logger.warning(f"Gotify推送失败: {resp.status}")
    except Exception as e:
        logger.warning(f"Gotify推送异常: {e}")

async def get_topic_latest_dynamics(topic_id: int, limit: int = 10):
    """获取话题最新动态列表"""
    start_time = time.time()
    api_data = {
        "url": "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/topic",
        "method": "GET",
        "verify": False,
    }
    params = {
        "topic_id": topic_id,
        "sort_by": "3",  # 最新
        "page_size": limit,
        "features": "itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,decorationCard"
    }
    result = await Api(**api_data).update_params(**params).result
    items = result.get("topic_card_list", {}).get("items", [])
    dynamics = [item["dynamic_card_item"] for item in items]
    elapsed = time.time() - start_time
    logger.debug(f"获取动态列表: {len(dynamics)}条, 耗时: {elapsed:.2f}s")
    return dynamics

async def check_user_in_reactions(dyn_id: str, target_uids: list, credential: Credential, cred_name: str):
    """检查目标用户是否在动态互动列表中（点赞/转发）"""
    start_time = time.time()
    dyn = dynamic.Dynamic(int(dyn_id), credential=credential)
    target_uids_str = [str(uid) for uid in target_uids]

    try:
        results = {uid: {"liked": False, "reposted": False} for uid in target_uids}
        offset = ""
        pages_fetched = 0

        # 最多查3页
        for page in range(3):
            reaction_data = await dyn.get_reaction(offset=offset)
            items = reaction_data.get("items", [])
            pages_fetched += 1

            for item in items:
                mid = str(item.get("mid"))
                if mid in target_uids_str:
                    action = item.get("action")
                    uid = int(mid)
                    if action == "赞了":
                        results[uid]["liked"] = True
                    elif action == "转发了":
                        results[uid]["reposted"] = True

            # 检查是否所有目标都找到了
            found_all = all(
                results[uid]["liked"] or results[uid]["reposted"]
                for uid in target_uids
            )

            if found_all or not reaction_data.get("has_more"):
                break

            offset = reaction_data.get("offset", "")
            await asyncio.sleep(1)

        elapsed = time.time() - start_time
        logger.debug(f"检查互动 (dyn:{dyn_id[:8]}.., cred:{cred_name}): {pages_fetched}页, 耗时: {elapsed:.2f}s")
        return results
    except Exception as e:
        logger.warning(f"获取互动失败 (dyn:{dyn_id[:8]}.., cred:{cred_name}): {e}")
        return {uid: {"liked": False, "reposted": False} for uid in target_uids}

async def check_user_in_comments(dyn_id: str, target_uids: list, credential: Credential, cred_name: str):
    """检查目标用户是否评论了动态"""
    start_time = time.time()
    try:
        dyn = dynamic.Dynamic(int(dyn_id), credential=credential)

        # 获取动态详情以确定正确的评论类型
        info = await dyn.get_info()
        basic = info.get("item", {}).get("basic", {})
        rid_str = basic.get("rid_str")
        comment_type = basic.get("comment_type")

        if not rid_str or not comment_type:
            return {}

        # 使用动态本身的 comment_type，而不是固定的 DYNAMIC(17)
        comments_data = await comment.get_comments(
            oid=int(rid_str),
            type_=comment.CommentResourceType(comment_type),
            page_index=1,
            credential=credential
        )

        replies = comments_data.get("replies") or []
        results = {}

        for reply in replies:
            mid = reply.get("mid")
            if mid in target_uids:
                content = reply.get("content", {}).get("message", "")
                results[mid] = content

        elapsed = time.time() - start_time
        logger.debug(f"检查评论 (dyn:{dyn_id[:8]}.., cred:{cred_name}): {len(replies)}条, 耗时: {elapsed:.2f}s")
        return results
    except Exception as e:
        logger.warning(f"获取评论失败 (dyn:{dyn_id[:8]}.., cred:{cred_name}): {e}")
        return {}

async def monitor_topic():
    """主监控循环"""
    cred_manager = CredentialManager(CREDENTIALS_DIR)
    seen_interactions = set()
    total_checks = 0
    total_found = 0

    logger.info("=" * 60)
    logger.info("监控启动")
    logger.info(f"话题ID: {TOPIC_ID}")
    logger.info(f"目标用户UID: {TARGET_UIDS}")
    logger.info(f"检查间隔: {CHECK_INTERVAL}秒")
    logger.info(f"请求延迟: {REQUEST_DELAY}秒")
    logger.info(f"凭据数量: {len(cred_manager.credentials)}")
    logger.info(f"多账号轮询: {'启用' if USE_MULTI_CREDENTIAL and len(cred_manager.credentials) > 1 else '禁用'}")
    logger.info(f"Gotify推送: {'启用' if ENABLE_GOTIFY else '禁用'}")
    logger.info("=" * 60)

    while True:
        try:
            total_checks += 1
            check_start = time.time()
            logger.info(f"【第{total_checks}轮检查】开始...")

            # 获取最新动态
            dynamics = await get_topic_latest_dynamics(TOPIC_ID, limit=DYNAMIC_LIMIT)
            await asyncio.sleep(REQUEST_DELAY)

            new_interaction_count = 0
            dynamics_checked = 0

            for dyn_item in dynamics:
                dyn_id = dyn_item["id_str"]
                dynamics_checked += 1

                author = dyn_item.get("modules", {}).get("module_author", {})
                author_name = author.get("name", "未知")
                author_mid = author.get("mid", "")
                pub_time = author.get("pub_time", "")

                # 获取凭据
                credential, cred_name = cred_manager.get_credential()

                # 检查互动
                reactions = await check_user_in_reactions(dyn_id, TARGET_UIDS, credential, cred_name)
                await asyncio.sleep(REQUEST_DELAY)

                for uid, data in reactions.items():
                    if data["liked"]:
                        interaction_key = f"{dyn_id}:{uid}:liked"
                        if interaction_key not in seen_interactions:
                            seen_interactions.add(interaction_key)
                            msg = f"🔥 UID {uid} 点赞了动态\n动态ID: {dyn_id}\n作者: {author_name} (UID: {author_mid})\n时间: {pub_time}"
                            logger.info(f"✓ [点赞] UID {uid} | 动态:{dyn_id[:12]}.. | 作者:{author_name}")
                            await send_gotify("B站互动监控 - 点赞", msg, priority=7)
                            new_interaction_count += 1
                            total_found += 1

                    if data["reposted"]:
                        interaction_key = f"{dyn_id}:{uid}:reposted"
                        if interaction_key not in seen_interactions:
                            seen_interactions.add(interaction_key)
                            msg = f"🔄 UID {uid} 转发了动态\n动态ID: {dyn_id}\n作者: {author_name} (UID: {author_mid})\n时间: {pub_time}"
                            logger.info(f"✓ [转发] UID {uid} | 动态:{dyn_id[:12]}.. | 作者:{author_name}")
                            await send_gotify("B站互动监控 - 转发", msg, priority=8)
                            new_interaction_count += 1
                            total_found += 1

                # 检查评论
                credential, cred_name = cred_manager.get_credential()
                comments = await check_user_in_comments(dyn_id, TARGET_UIDS, credential, cred_name)
                await asyncio.sleep(REQUEST_DELAY)

                for uid, content in comments.items():
                    interaction_key = f"{dyn_id}:{uid}:commented"
                    if interaction_key not in seen_interactions:
                        seen_interactions.add(interaction_key)
                        msg = f"💬 UID {uid} 评论了动态\n动态ID: {dyn_id}\n作者: {author_name} (UID: {author_mid})\n评论: {content}\n时间: {pub_time}"
                        logger.info(f"✓ [评论] UID {uid} | 动态:{dyn_id[:12]}.. | 内容:{content[:30]}")
                        await send_gotify("B站互动监控 - 评论", msg, priority=6)
                        new_interaction_count += 1
                        total_found += 1

            check_elapsed = time.time() - check_start

            # 统计信息
            cred_stats = cred_manager.get_stats()
            cred_usage = ", ".join([f"{name}:{count}" for name, count in cred_stats])

            if new_interaction_count == 0:
                logger.info(f"✗ 本轮无新互动 | 检查:{dynamics_checked}条动态 | 耗时:{check_elapsed:.1f}s | 账号使用:[{cred_usage}]")
            else:
                logger.info(f"✓ 本轮发现 {new_interaction_count} 个新互动 | 检查:{dynamics_checked}条 | 耗时:{check_elapsed:.1f}s | 累计:{total_found}个 | 追踪:{len(seen_interactions)}个")
                logger.info(f"  账号使用统计: [{cred_usage}]")

            # 限制缓存（保留最近2000个互动记录）
            if len(seen_interactions) > 2000:
                old_count = len(seen_interactions)
                seen_interactions = set(list(seen_interactions)[-1000:])
                logger.info(f"缓存清理: {old_count} -> {len(seen_interactions)}")

        except ResponseCodeException as e:
            logger.error(f"API错误: {e}")
            if "412" in str(e):
                logger.warning("⚠ 触发风控！等待5分钟...")
                await send_gotify("B站监控 - 风控警告", f"触发412错误，暂停5分钟\n错误: {e}", priority=9)
                await asyncio.sleep(300)
        except Exception as e:
            logger.error(f"未预期错误: {e}", exc_info=True)

        # 等待下一轮
        logger.debug(f"等待 {CHECK_INTERVAL} 秒后开始下一轮...")
        await asyncio.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    try:
        asyncio.run(monitor_topic())
    except KeyboardInterrupt:
        logger.info("监控已停止")
