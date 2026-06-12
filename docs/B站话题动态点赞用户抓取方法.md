# B站话题动态点赞用户抓取方法

本文记录对 B 站话题页动态与点赞用户列表的实测方法。示例话题：

```text
https://www.bilibili.com/v/topic/detail?topic_id=66066
```

## 结论

可以获取指定话题下最新动态，并进一步获取每条动态的点赞用户列表。

关键点：

- 话题最新动态列表可公开获取。
- 点赞用户明细需要登录 Cookie；未登录时接口返回空列表。
- 旧接口 `dynamic_like/v1/dynamic_like/spec_item_likes` 当前实测不可用，返回 404 HTML。
- 可用替代接口是动态详情页的互动列表接口：

```text
GET https://api.bilibili.com/x/polymer/web-dynamic/v1/detail/reaction
```

该接口会混合返回“赞了”和“转发了”等互动，需要按 `action === "赞了"` 过滤。

## 登录凭据

本目录下的登录脚本：

```powershell
python bili-login-save.py
```

脚本会生成 B 站二维码，扫码确认后将凭据保存到：

```text
credentials/bilibili_credential.json
```

凭据文件包含 `SESSDATA`、`bili_jct`、`DedeUserID`、`ac_time_value` 等字段。不要提交或公开该文件。

## 获取话题最新动态

话题动态列表接口：

```text
GET https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/topic
```

常用参数：

```text
topic_id=66066
sort_by=3
page_size=10
features=itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,decorationCard
```

其中：

- `sort_by=3` 表示最新。
- `sort_by=2` 表示热门。
- `page_size=10` 表示取 10 条。
- 翻页使用返回的 `data.topic_card_list.offset`。

本地脚本：

```powershell
node topic-capture.mjs 66066 --sort latest --limit 10 --fold-pages 0
```

## 获取动态点赞用户

对每条动态，取 `dynamic_card_item.id_str` 作为动态 ID，然后请求：

```text
GET https://api.bilibili.com/x/polymer/web-dynamic/v1/detail/reaction?id=<dynamic_id>&offset=&web_location=333.1369
```

需要带登录 Cookie。返回结构示例：

```json
{
  "code": 0,
  "data": {
    "has_more": false,
    "items": [
      {
        "action": "赞了",
        "mid": "309174565",
        "name": "用户名",
        "face": "https://..."
      }
    ],
    "offset": "{\"page\":2,\"like\":-1,\"repost\":-1}",
    "total": 4
  }
}
```

只保留点赞用户：

```js
const likedUsers = data.items.filter((item) => item.action === "赞了");
```

如果 `has_more=true`，继续将返回的 `offset` 作为下一页参数请求。

## 一键抓取最新 N 条的点赞用户

本地脚本：

```powershell
node topic-like-users.mjs 66066 --limit 10 --max-reaction-pages 60
```

输出文件：

```text
captures-like-users-full/topic_66066_latest_10_like_users.json
```

输出中每条动态包含：

- `dynamic_id`
- `dynamic_type`
- `author_name`
- `author_mid`
- `pub_time`
- `like_count`
- `reaction_total`
- `liked_users`
- `non_like_reactions`

`liked_users` 中每项包含：

- `mid`
- `name`
- `face`
- `desc`
- `attend`

## 注意事项

- 未登录请求 `detail/reaction` 会返回 `code=0`，但 `items=[]`、`total=0`。
- `reaction_total` 不是纯点赞数，可能包含转发等互动总数。
- 对高互动动态，抓取过程中点赞数可能继续变化，导致 `like_count` 和明细数量有轻微差异。
- 建议按 `mid` 对点赞用户去重。
- Cookie 属于敏感凭据，不要写入日志、提交 Git 或发送给他人。
