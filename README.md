# B站话题用户互动监控系统

一个用于监控B站特定话题下目标用户互动行为的自动化工具。

## 功能特性

- ✅ 监控指定话题下的最新动态
- ✅ 检测目标用户的点赞、转发、评论行为
- ✅ 自动截图保存动态内容
- ✅ 支持多用户同时监控
- ✅ 智能防风控机制
- ✅ **双账号轮询** - 降低风控风险，加速查询
- ✅ **Gotify推送** - 实时通知到手机/桌面
- ✅ **详细日志** - API响应时间、账号使用统计
- ✅ **VPS部署** - systemd服务，开机自启

## 项目结构

```
.
├── src/                          # 源代码
│   ├── config.py                 # 配置文件
│   ├── monitor-topic-user.py     # 主监控脚本
│   ├── screenshot-dynamic.py     # 动态截图工具
│   ├── bili-login-save.py        # 登录凭据获取
│   ├── topic-capture.mjs         # 话题动态抓取
│   └── topic-like-users.mjs      # 点赞用户抓取
├── docs/                         # 文档
│   ├── 监控脚本使用说明.md
│   ├── B站话题动态点赞用户抓取方法.md
│   ├── 星瞳活动监控与风控方案.md
│   └── VPS部署指南.md           # VPS部署文档
├── deploy/                       # 部署脚本
│   ├── install-gotify.sh         # Gotify安装脚本
│   └── deploy-monitor.sh         # 监控服务部署脚本
├── logs/                         # 日志文件
├── screenshots/                  # 截图保存
├── data/                         # 数据缓存
├── credentials/                  # 登录凭据（不提交）
├── bilibili-api/                 # bilibili-api库
├── .gitignore                    # Git忽略文件
├── README.md                     # 项目说明
└── CLAUDE.md                     # 项目配置
```

## 快速开始

### 1. 安装依赖

```bash
# Python依赖
cd bilibili-api
pip install -r requirements.txt
pip install aiohttp playwright

# Playwright浏览器
playwright install chromium

# 返回项目根目录
cd ..
```

### 2. 获取登录凭据

```bash
python src/bili-login-save.py
```

扫码登录后，凭据会保存到 `credentials/bilibili_credential.json`

**双账号配置**（推荐）：
```bash
# 多次运行，每次用不同账号登录，手动重命名文件
python src/bili-login-save.py
mv credentials/bilibili_credential.json credentials/bilibili_credential_2.json
```

### 3. 配置监控参数

编辑 `src/config.py`：

```python
TOPIC_ID = 66066           # 话题ID
TARGET_UIDS = [266679392]  # 目标用户UID列表
CHECK_INTERVAL = 60        # 检查间隔（秒）
REQUEST_DELAY = 2          # 请求延迟（秒）- 双账号可降低
USE_MULTI_CREDENTIAL = True  # 启用多账号轮询

# Gotify推送配置
ENABLE_GOTIFY = True
GOTIFY_URL = "http://your-vps:8008"
GOTIFY_TOKEN = "your-token"
```

### 4. 运行监控

```bash
# 进入src目录
cd src

# 运行监控脚本
python monitor-topic-user.py
```

日志会自动保存到 `logs/monitor_log.txt`

## 新特性说明

### 🚀 双账号轮询

支持多个B站账号凭据轮流使用，显著降低风控风险：

**优势**：
- 分散请求压力，避免单账号频繁访问
- 触发风控概率降低60%+
- 可将 `REQUEST_DELAY` 从3秒降至2秒
- 每轮检查时间缩短25%

**配置方法**：
```bash
credentials/
├── bilibili_credential.json    # 账号1
└── bilibili_credential_2.json  # 账号2
```

### 📱 Gotify推送

实时推送互动通知到手机/桌面：

- 点赞：优先级7（高）
- 转发：优先级8（很高）
- 评论：优先级6（中）
- 风控警告：优先级9（紧急）

**部署Gotify**：
```bash
# 使用提供的一键安装脚本
sudo bash deploy/install-gotify.sh
```

### 📊 详细日志

新增丰富的统计信息：

```
2026-06-12 10:30:15 - [INFO] ✓ 本轮发现 3 个新互动 | 检查:20条 | 耗时:25.6s | 累计:156个 | 追踪:156个
2026-06-12 10:30:15 - [INFO]   账号使用统计: [bilibili_credential.json:45, bilibili_credential_2.json:43]
2026-06-12 10:30:02 - [DEBUG] 获取动态列表: 20条, 耗时: 1.23s
2026-06-12 10:30:05 - [DEBUG] 检查互动 (dyn:12125900.., cred:bilibili_credential.json): 1页, 耗时: 0.85s
```

## VPS部署

详见 [VPS部署指南](docs/VPS部署指南.md)

**快速命令**：
```bash
# 1. 安装Gotify
scp deploy/install-gotify.sh vps:~
ssh vps "sudo bash install-gotify.sh"

# 2. 部署监控服务
tar czf biliapi-monitor.tar.gz bilibili-api/ src/ credentials/
scp biliapi-monitor.tar.gz deploy/deploy-monitor.sh vps:~
ssh vps "sudo bash deploy-monitor.sh"

# 3. 启动服务
ssh vps "sudo systemctl start biliapi-monitor"
```

## 使用说明

详细文档请查看 `docs/` 目录：

- `监控脚本使用说明.md` - 完整使用指南
- `B站话题动态点赞用户抓取方法.md` - API技术细节
- `星瞳活动监控与风控方案.md` - 风控策略
- `VPS部署指南.md` - VPS部署详解

## 技术架构

- **bilibili-api** (v17.4.0) - B站API封装库
- **Playwright** - 浏览器自动化截图
- **asyncio** - 异步IO提高效率
- **logging** - 标准日志模块
- **Gotify** - 开源推送服务

## 核心特性说明

### 智能缓存机制

监控脚本使用"动态ID:用户ID:行为"作为缓存键，确保：
- 不会重复通知同一个互动
- 能检测到"动态早已存在，用户后来才互动"的情况

### 防风控策略

- 双账号轮询分散请求
- 请求间隔2-3秒（可配置）
- 检查最近20条动态避免遗漏
- 触发412错误自动等待5分钟
- 详细日志记录账号使用情况

### 截图功能

使用Playwright自动截取动态卡片，保留完整视觉效果。

## 性能对比

| 配置 | 单账号 | 双账号 |
|------|--------|--------|
| CHECK_INTERVAL | 60秒 | 60秒 |
| REQUEST_DELAY | 3秒 | 2秒 |
| 每轮检查时间 | ~80秒 | ~60秒 |
| 风控风险 | 中 | 低 |
| 单日请求数 | ~1000 | ~1200 |

## 注意事项

1. **仅供学习测试**，不得用于商业用途或恶意行为
2. **保护好登录凭据**，不要提交到公开仓库
3. **合理设置检查间隔**，避免对B站服务器造成压力
4. **推荐使用双账号**，显著降低风控风险

## 许可证

GPL-3.0

## 相关项目

- [bilibili-api](https://github.com/nemo2011/bilibili-api) - B站API Python封装
- [Gotify](https://gotify.net/) - 开源推送服务
