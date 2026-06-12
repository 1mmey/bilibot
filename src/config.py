"""
配置文件 - 监控参数设置
"""

# 话题监控配置
TOPIC_ID = 66066  # 话题ID
TARGET_UIDS = [266679392]  # 目标用户UID列表（支持多个）

# 监控参数
CHECK_INTERVAL = 60  # 检查间隔（秒）
REQUEST_DELAY = 2  # 请求间延迟（秒，避免风控）
DYNAMIC_LIMIT = 20  # 每次获取的动态数量
USE_MULTI_CREDENTIAL = True  # 是否启用多账号轮询

# 文件路径
LOG_FILE = "../logs/monitor_log.txt"
CREDENTIALS_DIR = "../credentials"  # 凭据目录，支持多个文件
SCREENSHOT_DIR = "../screenshots"

# 截图配置
ENABLE_SCREENSHOT = False  # 是否启用自动截图
SCREENSHOT_QUALITY = 2  # 截图质量倍数（1或2）

# Gotify推送配置
ENABLE_GOTIFY = False  # 是否启用Gotify推送
GOTIFY_URL = "http://your-vps:8008"  # Gotify服务地址
GOTIFY_TOKEN = "your-app-token"  # Gotify应用Token
GOTIFY_PRIORITY = 5  # 推送优先级（0-10）
