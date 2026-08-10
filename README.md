# bilibot

`bilibot` 是一个用于监控 B 站指定话题下目标用户公开活动的 Python 脚本。它会定期拉取话题动态，检查目标用户是否发布动态、点赞、转发或评论，并将命中结果写入本地 SQLite；如果配置了 OneBot HTTP API，还可以推送到 QQ。

> 本项目只面向你明确配置的话题和目标 UID 工作。请控制请求频率，不要公开 Cookie、OneBot token、日志和活动留档。

## 功能特性

- 监控指定 B 站话题下的最新动态。
- 支持多个目标 UID。
- 识别目标用户的发布、点赞、转发、一级评论和楼中楼评论。
- 支持多账号凭据轮询，降低单账号请求压力。
- 使用 SQLite 留档并去重，重启后不会重复推送已记录事件。
- 支持 OneBot/NapCat QQ 私聊或群聊推送。
- 评论命中时可用 Playwright 截取评论区域并随 QQ 消息发送。
- 动态窗口可按高峰时段、窗口覆盖情况和新通知情况自适应扩缩。
- 日志支持按大小轮转，避免长期运行时单个日志文件无限增长。

## 项目结构

```text
.
├── README.md
├── requirements.txt
├── src/
│   ├── activity_archive.py       # SQLite 留档、去重和通知队列
│   ├── bili-login-save.py        # 扫码登录并保存 B 站凭据
│   ├── bili_client.py            # B 站话题、互动和评论接口封装
│   ├── config.example.py         # 配置模板，复制为 config.py 后使用
│   ├── credential_manager.py     # 凭据加载和多账号轮询
│   ├── monitor-topic-user.py     # 主监控入口
│   ├── notifier.py               # OneBot HTTP 推送客户端
│   ├── screenshot_dynamic.py     # 评论截图工具
│   └── time_utils.py             # 中国时区时间格式化
├── credentials/                  # 本地凭据
├── data/                         # SQLite 留档
├── logs/                         # 运行日志
└── screenshots/                  # 评论截图
```

## 环境要求

- Python 3.10 或更高版本。
- 可访问 B 站的网络环境。
- 一个可扫码登录的 B 站账号。
- 可选：NapCat 或其他兼容 OneBot HTTP API 的 QQ 机器人。
- 可选：Chromium/Playwright，用于评论截图。

## 安装

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

Linux/macOS:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

如果不需要评论截图，可以跳过 `playwright install chromium`，并在配置中关闭 `ENABLE_COMMENT_SCREENSHOT`。

## 快速开始

1. 复制配置模板。

Windows PowerShell:

```powershell
Copy-Item src\config.example.py src\config.py
```

Linux/macOS:

```bash
cp src/config.example.py src/config.py
```

2. 编辑 `src/config.py`。

至少需要配置：

```python
TOPIC_ID = 66066
TARGET_UIDS = [123456789]
ENABLE_ONEBOT = False
```

如果启用 QQ 推送，还需要配置：

```python
ENABLE_ONEBOT = True
ONEBOT_HTTP_URL = "http://localhost:3000"
ONEBOT_ACCESS_TOKEN = ""
ONEBOT_TARGET_TYPE = "private"  # private 或 group
ONEBOT_TARGET_ID = 123456789
```

3. 扫码登录并保存 B 站凭据。

```bash
python src/bili-login-save.py
```

登录成功后，凭据会保存到 `credentials/bilibili_credential.json`。如需多账号轮询，可以重复运行该命令，脚本会自动生成递增文件名。

4. 启动监控。

```bash
python src/monitor-topic-user.py
```

日志默认写入 `logs/monitor_log.txt`，活动留档默认写入 `data/activity_events.sqlite3`。

## 主要配置

话题和目标用户：

```python
TOPIC_ID = 66066
TARGET_UIDS = [123456789]
```

轮询和请求节奏：

```python
CHECK_INTERVAL = 5
REQUEST_DELAY = 0.5
DYNAMIC_SCAN_WORKERS = 5
USE_MULTI_CREDENTIAL = True
```

滑动动态窗口：

```python
DYNAMIC_HOT_SIZE = 20
DYNAMIC_PATROL_SIZE = 10
DYNAMIC_PATROL_OVERLAP = 1
DYNAMIC_ACTIVE_SIZE = 30
DYNAMIC_ACTIVE_OVERLAP = 5
DYNAMIC_ACTIVE_TIMEOUT_SECONDS = 1800
DYNAMIC_SENTINEL_SIZE = 5
DYNAMIC_SENTINEL_INTERVAL_SECONDS = 60
DYNAMIC_MAX_AGE_HOURS = 24
DYNAMIC_FEED_LIMIT_MAX = 240
DYNAMIC_FETCH_MARGIN = 20
DYNAMIC_PAGE_DELAY = 0.3
DYNAMIC_PATROL_DEADLINE_SECONDS = 60
```

`CHECK_INTERVAL` 是相邻话题列表轮询开始时间的目标间隔，不再是上一轮结束后的额外等待。动态深查由常驻优先队列持续执行：最新区和追赶区按短周期优先，旧区任务超过 `DYNAMIC_PATROL_DEADLINE_SECONDS` 后会获得更高优先级。常态模式每轮选择最新 20 条和一个向旧移动的 10 条巡航批次；命中新活动后，改为围绕最旧命中点重复检查 30 条，只有出现更旧的新命中才继续向旧移动，并每 60 秒检查最新 5 条作为哨兵。追赶到 24 小时边界后会继续运行 10 条旧区巡航兜底。

互动和评论页预算：

```python
MAX_REACTION_PAGES = 1
MAX_COMMENT_PAGES = 1
MAX_SUB_COMMENT_PAGES = 1
SUB_COMMENT_PAGE_SIZE = 10
```

评论截图：

```python
ENABLE_COMMENT_SCREENSHOT = True
SCREENSHOT_WORKERS = 2
SCREENSHOT_DIR = PROJECT_ROOT / "screenshots"
SCREENSHOT_CREDENTIAL_FILE = ""
SCREENSHOT_VIEWPORT_WIDTH = 1000
SCREENSHOT_VIEWPORT_HEIGHT = 1400
SCREENSHOT_DEVICE_SCALE_FACTOR = 2
SCREENSHOT_BLOCK_MEDIA = True
SCREENSHOT_PAGE_RECYCLE_AFTER = 50
SCREENSHOT_TIMEOUT_MS = 20000
SCREENSHOT_RETRY_ATTEMPTS = 2
SCREENSHOT_QUEUE_TIMEOUT_SECONDS = 15
SCREENSHOT_ATTEMPT_TIMEOUT_SECONDS = 45
SCREENSHOT_TOTAL_TIMEOUT_SECONDS = 135
```

监控进程会常驻一个 Chromium，并为每个截图 worker 保留独立的浏览器上下文和页面，以复用连接与静态资源缓存。页面超时只回收当前 worker 的页面，不会重启整个浏览器。

日志和本地数据：

```python
LOG_FILE = PROJECT_ROOT / "logs" / "monitor_log.txt"
LOG_LEVEL = "INFO"
LOG_MAX_BYTES = 100 * 1024 * 1024
LOG_BACKUP_COUNT = 14
CREDENTIALS_DIR = PROJECT_ROOT / "credentials"
ACTIVITY_DB_FILE = PROJECT_ROOT / "data" / "activity_events.sqlite3"
```

## 数据存储

`data/activity_events.sqlite3` 中主要包含三类表：

- `reaction_events`：发布、点赞、转发事件。互动接口不稳定返回发生时间，因此保存监控发现时间 `discovered_at` 和接口原始动作说明。
- `comment_events`：一级评论和楼中楼评论。`commented_at` 来自评论接口，`discovered_at` 是监控发现时间。
- `notification_outbox`：通知队列。发送失败的通知会保留为 `failed`，后续轮次会按退避策略补发。

旧版 `data/activity_events.jsonl` 不再读取，如确认无用可以删除。

## 测试

```powershell
python -m pytest -q
python -m pytest tests/test_behavior_simulation.py -q
```

`test_behavior_simulation.py` 会离线模拟两类目标用户行为：间隔较长的零散互动，以及 5–20 分钟内从新动态逐渐操作到旧动态的大批量会话。测试不访问 B 站，断言所有模拟互动均被发现，并检查平均、P95 和最大发现延迟。

## OneBot/NapCat 推送

开启 `ENABLE_ONEBOT` 后，脚本会调用 OneBot HTTP API：

- `ONEBOT_TARGET_TYPE = "private"` 时调用 `/send_private_msg`。
- `ONEBOT_TARGET_TYPE = "group"` 时调用 `/send_group_msg`。
- `ONEBOT_ACCESS_TOKEN` 非空时会通过 `Authorization: Bearer <token>` 发送。
- 评论截图成功时发送图文消息；图片发送失败时自动降级为纯文字通知。
