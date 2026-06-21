# B站监控服务 VPS 部署指南

## 环境要求

- Ubuntu 24.04 LTS 或相近版本
- Python 3.12+
- systemd
- 已部署 NapCat / OneBot HTTP，用于 QQ 推送

## 上传项目

本地打包时不要包含 `src/config.py`、日志、缓存和敏感凭据。凭据和配置需要部署时单独确认权限。

```bash
git archive --format=tar.gz -o biliapi-monitor.tar.gz HEAD
scp biliapi-monitor.tar.gz vps:/tmp/
```

在 VPS 上：

```bash
sudo mkdir -p /opt/biliapi-monitor
sudo tar xzf /tmp/biliapi-monitor.tar.gz -C /opt/biliapi-monitor
sudo useradd --system --create-home --shell /usr/sbin/nologin biliapi || true
sudo chown -R biliapi:biliapi /opt/biliapi-monitor
```

## 安装依赖

```bash
cd /opt/biliapi-monitor
sudo -u biliapi python3 -m venv .venv
sudo -u biliapi .venv/bin/pip install -r requirements.txt
sudo -u biliapi .venv/bin/playwright install chromium
```

## 配置监控

先从模板生成本地配置，再编辑配置：

```bash
sudo -u biliapi cp /opt/biliapi-monitor/src/config.example.py /opt/biliapi-monitor/src/config.py
sudo -u biliapi nano /opt/biliapi-monitor/src/config.py
```

重点确认：

```python
TOPIC_ID = 66066
TARGET_UIDS = [401315430]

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
ONEBOT_HTTP_URL = "http://127.0.0.1:3000"
ONEBOT_ACCESS_TOKEN = ""
ONEBOT_TARGET_TYPE = "private"
ONEBOT_TARGET_ID = 123456789
NOTIFICATION_WORKERS = 3
NOTIFICATION_RETRY_LIMIT_PER_ROUND = 5
```

凭据目录：

```text
/opt/biliapi-monitor/credentials/
```

确认权限：

```bash
sudo chown -R biliapi:biliapi /opt/biliapi-monitor/credentials
sudo chmod 700 /opt/biliapi-monitor/credentials
sudo chmod 600 /opt/biliapi-monitor/credentials/*.json
```

## systemd 服务

创建服务文件：

```bash
sudo nano /etc/systemd/system/biliapi-monitor.service
```

写入：

```ini
[Unit]
Description=Bilibili topic user activity monitor
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=biliapi
Group=biliapi
WorkingDirectory=/opt/biliapi-monitor
ExecStart=/opt/biliapi-monitor/.venv/bin/python /opt/biliapi-monitor/src/monitor-topic-user.py
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
```

启动：

```bash
sudo systemctl daemon-reload
sudo systemctl enable biliapi-monitor
sudo systemctl start biliapi-monitor
```

查看状态和日志：

```bash
sudo systemctl status biliapi-monitor
sudo journalctl -u biliapi-monitor -f
tail -f /opt/biliapi-monitor/logs/monitor_log.txt
```

## OneBot 连通性检查

如果 OneBot 设置了 token：

```bash
TOKEN=$(tr -d '\r\n' < /home/azureuser/.config/napcat/onebot-http-token)
curl -sS -H "Authorization: Bearer $TOKEN" http://127.0.0.1:3000/get_login_info
```

未设置 token 时：

```bash
curl -sS http://127.0.0.1:3000/get_login_info
```

## 活动留档

活动记录默认写入 SQLite：

```text
/opt/biliapi-monitor/data/activity_events.sqlite3
```

查看最近事件：

```bash
sqlite3 /opt/biliapi-monitor/data/activity_events.sqlite3 \
  "SELECT discovered_at,reaction_type,target_name,dynamic_id,substr(dynamic_text,1,80),notification_status FROM reaction_events ORDER BY discovered_at DESC LIMIT 10;"

sqlite3 /opt/biliapi-monitor/data/activity_events.sqlite3 \
  "SELECT commented_at,discovered_at,target_name,dynamic_id,substr(comment_text,1,100),screenshot_path,notification_status FROM comment_events ORDER BY commented_at DESC LIMIT 10;"

sqlite3 /opt/biliapi-monitor/data/activity_events.sqlite3 \
  "SELECT outbox_id,status,attempt_count,next_attempt_at,event_table,event_id,substr(last_error,1,120) FROM notification_outbox WHERE status IN ('pending','failed') ORDER BY outbox_id ASC;"
```

该数据库也用于重启后的去重和 QQ 推送补发，不建议随意删除。旧版 `/opt/biliapi-monitor/data/activity_events.jsonl` 不再读取，切换后可直接删除。

字段说明：

- `reaction_events.discovered_at` 是发现点赞/转发/发布活动的北京时间；B 站互动接口目前没有稳定提供点赞/转发发生时间。
- `comment_events.commented_at` 是评论接口 `ctime` 转成的北京时间，`discovered_at` 是监控发现时间。
- `notification_outbox.status='sent'` 表示已由 OneBot 发出；`pending` / `failed` 会在后续轮次按 `next_attempt_at` 补发。

评论截图默认写入：

```text
/opt/biliapi-monitor/screenshots/
```

截图只在命中评论事件时生成，并会随 OneBot 消息发送。

## 故障排查

服务无法启动：

```bash
sudo journalctl -u biliapi-monitor -n 80
sudo -u biliapi /opt/biliapi-monitor/.venv/bin/python -m compileall /opt/biliapi-monitor/src
```

推送失败：

- 确认 `ONEBOT_HTTP_URL` 和端口正确。
- 如果 OneBot 配置了 secret，确认 `ONEBOT_ACCESS_TOKEN` 已填写。
- 私聊目标必须是 NapCat 登录账号的好友，群聊目标要求该账号在群内。
- 查看 NapCat 服务日志。

触发风控：

- 增大 `REQUEST_DELAY`。
- 增大 `CHECK_INTERVAL`。
- 降低 `DYNAMIC_LIMIT`、`MAX_REACTION_PAGES`、`MAX_COMMENT_PAGES`。
- 降低 `CHECK_WORKERS`，或把 `REQUEST_DELAY` 提高到 `1.0`。
- 暂停服务，等待登录态恢复稳定。

## 维护命令

```bash
sudo systemctl restart biliapi-monitor
sudo systemctl stop biliapi-monitor
sudo journalctl -u biliapi-monitor -n 100
sudo journalctl --vacuum-time=7d
```

## 安全建议

- 不要公开 `credentials/`、Cookie、OneBot token 或活动留档。
- 不要把 OneBot HTTP 端口直接暴露到公网。
- 只做低频、有限候选集合监控。
- 出现验证码、登录异常或接口异常时停止自动请求，等待人工处理。
