# B站话题用户活动监控

用于低频监控指定 B 站话题下目标用户的公开活动痕迹：

- 发布话题相关动态
- 点赞候选动态
- 转发候选动态
- 在候选动态下评论

推送方式只保留 QQ / OneBot（NapCat）。检测到活动后，脚本会写入本地 SQLite 留档：`data/activity_events.sqlite3`。
当命中评论事件时，脚本会尝试截取评论所在页面并随 QQ 消息一起推送。

## 发行版结构

```text
.
├── requirements.txt
├── src/
│   ├── config.example.py         # 配置模板
│   ├── config.py                 # 本地监控配置，不提交
│   ├── monitor-topic-user.py     # 主监控程序
│   ├── bili_client.py            # B站接口封装
│   ├── credential_manager.py     # 登录凭据加载与轮询
│   ├── notifier.py               # OneBot推送
│   ├── activity_archive.py       # 活动SQLite留档
│   ├── time_utils.py             # 北京时间格式化
│   ├── screenshot_dynamic.py     # 评论截图
│   └── bili-login-save.py        # 扫码登录保存凭据
└── docs/
    ├── 监控脚本使用说明.md
    ├── OneBot推送配置指南.md
    └── VPS部署指南.md
```

本地配置和运行数据 `src/config.py`、`credentials/`、`logs/`、`data/`、`screenshots/` 不提交到发行包。

## 安装

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
```

Linux / macOS：

```bash
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

## 获取登录凭据

```bash
python src/bili-login-save.py
```

扫码登录后，凭据会保存到 `credentials/bilibili_credential.json`。多账号轮询时重复运行即可，脚本会自动生成递增文件名。

## 配置

先从模板生成本地配置，再编辑 `src/config.py`：

```bash
copy src\config.example.py src\config.py
```

Linux / macOS：

```bash
cp src/config.example.py src/config.py
```

重点配置项：

```python
TOPIC_ID = 66066
TARGET_UIDS = [266679392]

CHECK_INTERVAL = 5
REQUEST_DELAY = 0.5
DYNAMIC_LIMIT = 20
DYNAMIC_PAGE_DELAY = 0.3
ENABLE_ADAPTIVE_DYNAMIC_LIMIT = True
DYNAMIC_LIMIT_MAX = 50
DYNAMIC_LIMIT_STEP = 10
DYNAMIC_LIMIT_BURST = 50
DYNAMIC_LIMIT_BURST_ROUNDS = 8
DYNAMIC_LIMIT_DECAY_ROUNDS = 6
DYNAMIC_EXPAND_TAIL_AGE_MINUTES = 90
DYNAMIC_SHRINK_TAIL_AGE_MINUTES = 240
DYNAMIC_PEAK_HOURS = [13, 14, 15, 22]
DYNAMIC_LIMIT_PEAK = 50
CHECK_WORKERS = 3
MAX_REACTION_PAGES = 1
MAX_COMMENT_PAGES = 1
MAX_SUB_COMMENT_PAGES = 1
SUB_COMMENT_PAGE_SIZE = 10
USE_MULTI_CREDENTIAL = True

ENABLE_COMMENT_SCREENSHOT = True
SCREENSHOT_WORKERS = 1
SCREENSHOT_DIR = PROJECT_ROOT / "screenshots"
ACTIVITY_DB_FILE = PROJECT_ROOT / "data" / "activity_events.sqlite3"

ENABLE_ONEBOT = True
ONEBOT_HTTP_URL = "http://localhost:3000"
ONEBOT_ACCESS_TOKEN = ""
ONEBOT_TARGET_TYPE = "private"
ONEBOT_TARGET_ID = 123456789
NOTIFICATION_WORKERS = 3
NOTIFICATION_RETRY_LIMIT_PER_ROUND = 5
```

## 运行

```bash
python src/monitor-topic-user.py
```

日志默认写入 `logs/monitor_log.txt`。活动留档默认写入 `data/activity_events.sqlite3`，并用于重启后的事件去重。

SQLite 中按事件类型分表：

- `reaction_events`：发布、点赞、转发。B 站互动接口目前没有稳定返回点赞/转发发生时间，所以这里保存发现时间 `discovered_at`，以及接口返回的 `action_desc` 作为原始提示。
- `comment_events`：评论和楼中楼子评论。`commented_at` 来自评论接口 `ctime`，`discovered_at` 是监控发现该评论的北京时间。
- `notification_outbox`：QQ 推送队列。`status='sent'` 表示已经由 OneBot 发出；`pending` / `failed` 会在后续轮次补发。

旧版 `data/activity_events.jsonl` 不再读取，可直接删除。评论截图默认写入 `screenshots/`，成功后会作为 OneBot 图文消息一并发送。评论截图和推送在后台通知任务中执行，不阻塞下一轮动态扫描；同一条评论仍保持文字和图片同步发送。

动态窗口支持自适应扩容：基础窗口由 `DYNAMIC_LIMIT` 决定；当窗口末尾动态仍很新、命中目标用户或进入 `DYNAMIC_PEAK_HOURS` 时，会按 `DYNAMIC_LIMIT_STEP` 扩大，最高不超过 `DYNAMIC_LIMIT_MAX`。默认配置按远端历史命中分布设置为平时 20 条、高峰 50 条。安静多轮且窗口覆盖时间充足后，会逐步回落，避免长期高频深翻。

## 风控边界

- 只监控明确的话题、动态或候选集合。
- 不做全站扫描、关键词穷举、代理池轮换或验证码绕过。
- 出现 412、429、403、验证码或登录异常时应降速或暂停。
- 不要公开 `credentials/`、Cookie、OneBot token、日志或活动留档。

## 文档

- [监控脚本使用说明](docs/监控脚本使用说明.md)
- [OneBot推送配置指南](docs/OneBot推送配置指南.md)
- [VPS部署指南](docs/VPS部署指南.md)
