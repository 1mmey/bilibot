"""
配置模板 - 复制为 src/config.py 后按本地环境修改。
"""

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 话题监控配置
TOPIC_ID = 66066  # 话题ID
TARGET_UIDS = [123456789]  # 目标用户UID列表（支持多个）

# 监控参数
CHECK_INTERVAL = 5  # 相邻话题列表轮询开始时间的目标间隔（秒）
REQUEST_DELAY = 0.5  # 单个 worker 内阶段延迟（秒）
DYNAMIC_HOT_SIZE = 20  # 常态每轮优先深查的最新动态数量
DYNAMIC_PATROL_SIZE = 10  # 常态每轮向旧巡航的动态数量
DYNAMIC_PATROL_OVERLAP = 1  # 相邻巡航批次保留 1 条边界复查，缩短完整巡航周期
DYNAMIC_ACTIVE_SIZE = 30  # 命中后围绕最旧命中点重复跟随的动态数量
DYNAMIC_ACTIVE_OVERLAP = 5  # 相邻追赶批次的重叠数量
DYNAMIC_ACTIVE_TIMEOUT_SECONDS = 1800  # 最后一次命中多久后退出追赶模式
DYNAMIC_SENTINEL_SIZE = 5  # 追赶模式下低频复查的最新动态数量
DYNAMIC_SENTINEL_INTERVAL_SECONDS = 60  # 追赶模式下新区哨兵间隔
DYNAMIC_MAX_AGE_HOURS = 24  # 巡航与追赶覆盖的最大动态年龄
DYNAMIC_FEED_LIMIT_MAX = 240  # 单轮话题列表最多向旧拉取的动态数量
DYNAMIC_FETCH_MARGIN = 20  # 锚点定位时额外拉取的动态数量
DYNAMIC_PAGE_DELAY = 0.3  # 话题动态多页拉取时的页间延迟
USE_MULTI_CREDENTIAL = True  # 是否启用多账号轮询
DYNAMIC_SCAN_WORKERS = 5  # 同时深查互动和评论的动态数量；单凭据实测7会触发风控
DYNAMIC_PATROL_DEADLINE_SECONDS = 60  # 旧区任务进入队列后的目标完成期限，用于兼顾新区延迟和最坏巡航时间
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
SCREENSHOT_BLOCK_MEDIA = True  # 阻止视频/音频资源，保留评论图片、头像和表情
SCREENSHOT_PAGE_RECYCLE_AFTER = 50  # 每个 worker 完成若干次截图后重建页面，避免长期页面状态累积
SCREENSHOT_TIMEOUT_MS = 20000
SCREENSHOT_RETRY_ATTEMPTS = 2  # 评论没有渲染出来或截图失败时，重建当前 worker 页面后重试
SCREENSHOT_RETRY_DELAY_SECONDS = 5  # 两次截图尝试之间的等待时间
SCREENSHOT_QUEUE_TIMEOUT_SECONDS = 15  # 单独限制等待截图 worker 的时间
SCREENSHOT_ATTEMPT_TIMEOUT_SECONDS = 45  # 单次截图尝试超时
SCREENSHOT_TOTAL_TIMEOUT_SECONDS = 135  # 覆盖两次完整的排队与执行预算，并保留清理余量
SCREENSHOT_FALLBACK_TIMEOUT_SECONDS = 8  # 网页截图失败后生成 API 提示图的独立预算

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
