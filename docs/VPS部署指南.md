# B站监控服务 VPS部署指南

## 环境要求

- Ubuntu 24.04 LTS
- Python 3.12+
- systemd
- 至少512MB内存

## 快速部署

### 1. 安装Gotify推送服务（可选）

```bash
# 上传脚本到VPS
scp deploy/install-gotify.sh vps:~

# 在VPS上执行
ssh vps
sudo bash install-gotify.sh
```

访问 `http://你的VPS:8008` 登录：
- 默认账号：admin / admin
- 立即修改密码！
- 创建应用获取Token

### 2. 部署监控服务

```bash
# 在本地打包项目
tar czf biliapi-monitor.tar.gz bilibili-api/ src/ credentials/

# 上传到VPS
scp biliapi-monitor.tar.gz vps:/tmp/
scp deploy/deploy-monitor.sh vps:~

# 在VPS上部署
ssh vps
sudo bash deploy-monitor.sh
# 按提示上传文件后继续

# 解压上传的文件
sudo tar xzf /tmp/biliapi-monitor.tar.gz -C /opt/biliapi-monitor/
```

### 3. 配置服务

```bash
# 编辑配置
sudo nano /opt/biliapi-monitor/src/config.py
```

修改以下配置：

```python
# 目标监控
TOPIC_ID = 66066
TARGET_UIDS = [你的目标UID]

# 多账号支持
USE_MULTI_CREDENTIAL = True  # 启用双账号轮询
REQUEST_DELAY = 2  # 降低到2秒（双账号可以更激进）

# Gotify推送
ENABLE_GOTIFY = True
GOTIFY_URL = "http://localhost:8008"
GOTIFY_TOKEN = "你的Token"
```

### 4. 启动服务

```bash
# 启动
sudo systemctl start biliapi-monitor

# 查看状态
sudo systemctl status biliapi-monitor

# 查看实时日志
sudo journalctl -u biliapi-monitor -f

# 停止服务
sudo systemctl stop biliapi-monitor
```

## 双账号配置

在 `credentials/` 目录下创建多个凭据文件：

```bash
credentials/
├── bilibili_credential.json      # 账号1
├── bilibili_credential_2.json    # 账号2
└── bilibili_credential_3.json    # 账号3（可选）
```

脚本会自动轮询使用所有凭据，降低风控风险。

## 日志说明

### 详细日志格式

```
2026-06-12 10:30:00 - [INFO] 【第1轮检查】开始...
2026-06-12 10:30:02 - [DEBUG] 获取动态列表: 20条, 耗时: 1.23s
2026-06-12 10:30:05 - [DEBUG] 检查互动 (dyn:12125900.., cred:bilibili_credential.json): 1页, 耗时: 0.85s
2026-06-12 10:30:10 - [INFO] ✓ [点赞] UID 266679392 | 动态:121259007979.. | 作者:格式嗝ono
2026-06-12 10:30:15 - [INFO] ✓ 本轮发现 1 个新互动 | 检查:20条 | 耗时:15.3s | 累计:5个 | 追踪:5个
2026-06-12 10:30:15 - [INFO]   账号使用统计: [bilibili_credential.json:10, bilibili_credential_2.json:8]
```

### 日志级别

- `INFO` - 正常运行信息
- `DEBUG` - 详细调试信息（API响应时间、账号使用等）
- `WARNING` - 警告（API失败、风控等）
- `ERROR` - 错误

调整日志级别：

```python
# 在monitor-topic-user.py中修改
logging.basicConfig(
    level=logging.DEBUG,  # 改为DEBUG查看更多细节
    ...
)
```

## 性能优化

### 双账号策略

| 配置 | 单账号 | 双账号 |
|------|--------|--------|
| CHECK_INTERVAL | 60秒 | 60秒 |
| REQUEST_DELAY | 3秒 | 2秒 |
| 每轮检查时间 | ~80秒 | ~60秒 |
| 风控风险 | 中 | 低 |

### 推荐配置

```python
# 双账号激进模式
USE_MULTI_CREDENTIAL = True
REQUEST_DELAY = 2
CHECK_INTERVAL = 45  # 可降低到45秒

# 单账号保守模式
USE_MULTI_CREDENTIAL = False
REQUEST_DELAY = 3
CHECK_INTERVAL = 60
```

## 故障排查

### 服务无法启动

```bash
# 查看详细错误
sudo journalctl -u biliapi-monitor -n 50

# 检查Python环境
sudo -u biliapi /opt/biliapi-monitor/venv/bin/python3 --version

# 手动测试
cd /opt/biliapi-monitor/src
sudo -u biliapi ../venv/bin/python3 monitor-topic-user.py
```

### Gotify推送失败

```bash
# 测试Gotify连通性
curl -X POST "http://localhost:8008/message?token=YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title":"测试","message":"测试消息","priority":5}'

# 检查配置
grep -E "GOTIFY|ENABLE" /opt/biliapi-monitor/src/config.py
```

### 触发风控

日志出现 `⚠ 触发风控！等待5分钟...`：

1. 脚本会自动等待5分钟
2. 考虑增加 `REQUEST_DELAY`
3. 确保使用多个凭据
4. 降低 `CHECK_INTERVAL`

## 维护命令

```bash
# 重启服务
sudo systemctl restart biliapi-monitor

# 查看最近100条日志
sudo journalctl -u biliapi-monitor -n 100

# 导出日志
sudo journalctl -u biliapi-monitor --since "1 hour ago" > monitor.log

# 更新配置后重启
sudo systemctl restart biliapi-monitor

# 清理旧日志
sudo journalctl --vacuum-time=7d
```

## 安全建议

1. **凭据保护**：不要将 `credentials/` 提交到公开仓库
2. **Gotify访问控制**：设置防火墙规则限制8008端口访问
3. **定期更新**：及时更新B站凭据避免失效

## 监控指标

脚本会输出以下统计信息：

- **检查轮次**：总共执行了多少次检查
- **本轮互动**：当前轮次发现的新互动数
- **累计互动**：启动以来总共发现的互动数
- **追踪记录**：内存中缓存的互动键数量
- **账号使用**：每个凭据被使用的次数
- **耗时统计**：API响应时间和总检查时间

示例输出：

```
✓ 本轮发现 3 个新互动 | 检查:20条 | 耗时:25.6s | 累计:156个 | 追踪:156个
  账号使用统计: [bilibili_credential.json:45, bilibili_credential_2.json:43]
```
