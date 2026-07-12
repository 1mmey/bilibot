"""
配置模板 - 复制为 src/config.py 后按本地环境修改。
"""

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 话题监控配置
TOPIC_ID = 66066  # 话题ID
TARGET_UIDS = [123456789]  # 目标用户UID列表（支持多个）

# 监控参数
CHECK_INTERVAL = 5  # 每轮结束后的等待时间（秒）
REQUEST_DELAY = 0.5  # 单个 worker 内阶段延迟（秒）
DYNAMIC_LIMIT = 20  # 平时每轮获取的动态数量
DYNAMIC_PAGE_DELAY = 0.3  # 话题动态多页拉取时的页间延迟
ENABLE_ADAPTIVE_DYNAMIC_LIMIT = True  # 高峰期自动扩大动态检查窗口
DYNAMIC_LIMIT_MAX = 50  # 自适应动态窗口上限；超过 40 时会用 offset 翻页
DYNAMIC_LIMIT_STEP = 10  # 每次扩大或回落的动态条数
DYNAMIC_LIMIT_BURST = 50  # 命中目标用户后短时间保持的动态窗口
DYNAMIC_LIMIT_BURST_ROUNDS = 3  # 发现新通知后保持扩大窗口的轮数
DYNAMIC_LIMIT_DECAY_ROUNDS = 6  # 安静多少轮后回落一次窗口
DYNAMIC_EXPAND_TAIL_AGE_MINUTES = 60  # 窗口末尾动态小于该年龄时认为话题拥塞
DYNAMIC_SHRINK_TAIL_AGE_MINUTES = 240  # 窗口末尾动态大于该年龄且安静时才回落
DYNAMIC_PEAK_HOURS = [13, 14, 15, 22]  # 远端历史命中最集中的高风险小时段
DYNAMIC_LIMIT_PEAK = 50  # 高风险小时段的最低动态窗口
USE_MULTI_CREDENTIAL = True  # 是否启用多账号轮询
CHECK_WORKERS = 3  # 同时检查的动态数量
MAX_REACTION_PAGES = 1  # 单条动态最多检查的互动页数
MAX_COMMENT_PAGES = 1  # 单条动态最多检查的评论页数
MAX_SUB_COMMENT_PAGES = 1  # 每条一级评论最多检查的子评论页数
SUB_COMMENT_PAGE_SIZE = 10  # 子评论每页条数，B站接口最大通常为20
COMMENT_META_CACHE_SIZE = 2000  # 评论区元数据缓存上限，避免长期运行时无限增长
RECENT_EVENT_CACHE_SIZE = 5000  # 进程内近期事件缓存上限，持久去重仍由 SQLite 保证

# 文件路径
LOG_FILE = PROJECT_ROOT / "logs" / "monitor_log.txt"
LOG_LEVEL = "INFO"
LOG_MAX_BYTES = 100 * 1024 * 1024  # 单个日志文件最大 100MB；设为 0 可关闭应用内轮转
LOG_BACKUP_COUNT = 14  # 最多保留 14 个历史日志文件，连同当前日志约 1.5GB
CREDENTIALS_DIR = PROJECT_ROOT / "credentials"  # 凭据目录，支持多个文件
ACTIVITY_DB_FILE = PROJECT_ROOT / "data" / "activity_events.sqlite3"

# 评论截图配置
ENABLE_COMMENT_SCREENSHOT = True  # 评论命中时截图并随 QQ 推送
SCREENSHOT_WORKERS = 2  # 同时执行的评论截图任务数；当前服务器验证可支持 2，不建议继续提高
SCREENSHOT_DIR = PROJECT_ROOT / "screenshots"
SCREENSHOT_CREDENTIAL_FILE = ""  # 留空时自动使用 credentials/ 下第一个凭据
SCREENSHOT_VIEWPORT_WIDTH = 1000
SCREENSHOT_VIEWPORT_HEIGHT = 1400
SCREENSHOT_DEVICE_SCALE_FACTOR = 2
SCREENSHOT_TIMEOUT_MS = 20000
SCREENSHOT_RETRY_ATTEMPTS = 3  # 评论没有渲染出来或截图失败时，从头重试的次数
SCREENSHOT_RETRY_DELAY_SECONDS = 5  # 两次截图尝试之间的等待时间
SCREENSHOT_ATTEMPT_TIMEOUT_SECONDS = 45  # 单次截图尝试超时
SCREENSHOT_TOTAL_TIMEOUT_SECONDS = 60  # 包含等待截图 worker 和全部重试，超时后立即降级为文字通知

# OneBot (NapCat) 推送配置
ENABLE_ONEBOT = False  # 是否启用OneBot推送
ONEBOT_HTTP_URL = "http://localhost:3000"  # OneBot HTTP API地址
ONEBOT_ACCESS_TOKEN = ""  # OneBot访问令牌，未设置secret时留空
ONEBOT_TARGET_TYPE = "private"  # 推送类型: private(私聊) 或 group(群聊)
ONEBOT_TARGET_ID = 0  # 目标QQ号或群号
ONEBOT_TIMEOUT_SECONDS = 20  # OneBot HTTP 响应超时；过短可能导致消息已发出但程序误判失败后补发
NOTIFICATION_WORKERS = 3  # 同时执行的 OneBot 发送任务数
NOTIFICATION_RETRY_LIMIT_PER_ROUND = 5  # 每轮最多补发的失败/待发送通知数
SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 30  # 收到退出信号后等待后台通知任务完成的最长时间
