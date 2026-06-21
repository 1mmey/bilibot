# OneBot (NapCat) 推送配置指南

本项目支持通过 OneBot 协议（NapCat实现）发送QQ通知。

## 什么是 NapCat

NapCat 是基于 NTQQ 的 OneBot 11 协议实现，可以让你的程序通过HTTP API发送QQ消息。

**官方仓库**: https://github.com/NapNeko/NapCatQQ

## 快速开始

### 1. 安装 NapCat

参考官方文档安装 NapCat：
https://napneko.github.io/zh-CN/

推荐方式：
- Windows: 下载Release版本直接运行
- Linux: Docker部署

### 2. 配置 NapCat

启动 NapCat 后，配置 HTTP API：

**config/onebot11.json**:
```json
{
  "http": {
    "enable": true,
    "host": "0.0.0.0",
    "port": 3000,
    "secret": "",
    "enablePost": false
  }
}
```

### 3. 配置监控脚本

如果还没有本地配置，先从模板复制：

```bash
copy src\config.example.py src\config.py
```

Linux / macOS：

```bash
cp src/config.example.py src/config.py
```

然后编辑 `src/config.py`：

```python
# OneBot (NapCat) 推送配置
ENABLE_ONEBOT = True
ONEBOT_HTTP_URL = "http://localhost:3000"  # NapCat HTTP API地址
ONEBOT_ACCESS_TOKEN = ""  # 配置了secret时填写
ONEBOT_TARGET_TYPE = "private"  # 推送类型: private(私聊) 或 group(群聊)
ONEBOT_TARGET_ID = 你的QQ号  # 目标QQ号或群号
```

**参数说明**：

- `ENABLE_ONEBOT`: 是否启用OneBot推送
- `ONEBOT_HTTP_URL`: NapCat的HTTP API地址
  - 本地运行: `http://localhost:3000`
  - 远程服务器: `http://服务器IP:3000`
- `ONEBOT_ACCESS_TOKEN`: OneBot HTTP 的访问令牌；NapCat 未设置 secret 时留空
- `ONEBOT_TARGET_TYPE`: 推送类型
  - `private`: 发送到私聊（推荐，给自己发消息）
  - `group`: 发送到群聊
- `ONEBOT_TARGET_ID`: 目标ID
  - 私聊: 填你自己的QQ号
  - 群聊: 填群号

### 4. 测试推送

启动监控脚本：
```bash
python src/monitor-topic-user.py
```

当检测到互动时，你的QQ会收到消息通知。
如果检测到评论且评论截图启用，消息会附带一张评论截图。

## 消息格式

### 点赞通知
```
🔥 UID 266679392 点赞了动态
动态ID: 1212590007797153795
作者: 格式嗝ono (UID: 321635005)
时间: 17分钟前
```

### 转发通知
```
🔄 UID 266679392 转发了动态
动态ID: 1212590007797153795
作者: 格式嗝ono (UID: 321635005)
时间: 17分钟前
```

### 评论通知
```
💬 UID 266679392 评论了动态
动态ID: 1212590007797153795
作者: 格式嗝ono (UID: 321635005)
评论: 这个太有意思了
时间: 17分钟前
```

评论通知会使用 OneBot 消息段发送：一个文本段和一个图片段。图片来自 `screenshots/` 下的本地截图文件。

## 常见问题

### Q: 推送失败怎么办？

检查以下几点：

1. **NapCat是否正常运行**
   ```bash
   # 测试API连通性
   curl http://localhost:3000/get_login_info
   ```

2. **端口是否正确**
   - 默认端口是3000，确认config中配置的端口

3. **目标ID是否正确**
   - 私聊：必须是NapCat登录的QQ的好友
   - 群聊：NapCat登录的QQ必须在群里

4. **查看日志**
   - 监控脚本会输出推送错误信息
   - 查看NapCat的日志

### Q: 可以同时推送到多个QQ或群吗？

目前只支持单个目标。如需多目标推送，可以：
1. 创建一个群，把需要通知的人都拉进去
2. 配置为群聊推送

### Q: 能否自定义消息格式？

可以。修改 `src/monitor-topic-user.py` 中的 `format_event_message()`：

```python
def format_event_message(event):
    return f"自定义格式\n动态: {event['dynamic_id']}\n..."
```

### Q: 为什么有时候收不到通知？

可能原因：
1. NapCat被腾讯风控（短时间大量消息）
2. 网络连接问题
3. QQ消息被屏蔽（检查QQ的消息设置）

建议使用 `private` 推送给自己，比较稳定。

## 进阶配置

### Docker部署NapCat

```bash
docker run -d \
  --name napcat \
  -p 3000:3000 \
  -v /path/to/config:/app/config \
  mlikiowa/napcat-docker:latest
```

### 使用WebSocket推送（更高效）

NapCat也支持WebSocket，但本项目当前使用HTTP API（更简单）。

如需WebSocket，可以在 `src/notifier.py` 中新增对应的推送实现。

## 参考链接

- NapCat官方文档: https://napneko.github.io/
- OneBot标准: https://github.com/botuniverse/onebot
- QQ机器人开发: https://bot.q.qq.com/wiki/
