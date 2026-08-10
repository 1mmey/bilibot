from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any

from bilibili_api import Credential, comment, dynamic
from bilibili_api.utils.network import Api

from time_utils import format_china_timestamp


logger = logging.getLogger(__name__)

FEATURES = "itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,decorationCard"
# The topic feed can return a stale slice when page_size=50; 40 preserves latest order.
TOPIC_FEED_PAGE_SIZE = 40


class BiliTopicClient:
    """Bilibili topic feed, reaction and comment probes used by the monitor."""

    def __init__(self, comment_meta_cache_size: int = 2000):
        self._comment_meta_cache_size = max(0, int(comment_meta_cache_size))
        self._comment_meta_cache: OrderedDict[str, tuple[str, int]] = OrderedDict()

    async def get_topic_latest_dynamics(self, topic_id: int, limit: int, page_delay: float = 0.0) -> list[dict[str, Any]]:
        start_time = time.time()
        api_data = {
            "url": "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/topic",
            "method": "GET",
            "verify": False,
        }

        limit = max(1, int(limit))
        dynamics: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        offset = ""
        has_more = True
        pages = 0

        while len(dynamics) < limit and has_more:
            page_size = min(TOPIC_FEED_PAGE_SIZE, limit - len(dynamics))
            params = {
                "topic_id": topic_id,
                "sort_by": "3",
                "page_size": page_size,
                "features": FEATURES,
            }
            if offset:
                params["offset"] = offset

            result = await Api(**api_data).update_params(**params).result
            card_list = result.get("topic_card_list", {}) or {}
            items = card_list.get("items", []) or []
            pages += 1
            new_count = 0

            for item in items:
                dyn_item = item.get("dynamic_card_item", {}) or {}
                if not dyn_item:
                    continue
                dyn_id = _dynamic_key(dyn_item)
                if dyn_id and dyn_id in seen_ids:
                    continue
                if dyn_id:
                    seen_ids.add(dyn_id)
                dynamics.append(dyn_item)
                new_count += 1
                if len(dynamics) >= limit:
                    break

            has_more = bool(card_list.get("has_more"))
            offset = str(card_list.get("offset") or "")
            logger.debug(
                "话题动态页拉取: topic=%s page=%s page_size=%s items=%s new=%s total=%s has_more=%s offset=%s",
                topic_id,
                pages,
                page_size,
                len(items),
                new_count,
                len(dynamics),
                has_more,
                bool(offset),
            )

            if not offset or not new_count:
                break
            if len(dynamics) < limit and has_more and page_delay > 0:
                await asyncio.sleep(page_delay)

        elapsed = time.time() - start_time
        logger.info("话题动态拉取完成: topic=%s limit=%s got=%s pages=%s has_more=%s elapsed=%.2fs", topic_id, limit, len(dynamics), pages, has_more, elapsed)
        return dynamics

    async def find_target_reactions(
        self,
        dyn_id: str,
        target_uids: list[int],
        credential: Credential,
        cred_name: str,
        max_pages: int,
        page_delay: float,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        start_time = time.time()
        dyn = dynamic.Dynamic(int(dyn_id), credential=credential)
        target_uids_str = {str(uid) for uid in target_uids}
        offset = ""
        events: list[dict[str, Any]] = []
        scanned = 0
        pages_fetched = 0
        has_more = False

        for page in range(1, max_pages + 1):
            reaction_data = await dyn.get_reaction(offset=offset)
            items = reaction_data.get("items", []) or []
            scanned += len(items)
            pages_fetched += 1
            has_more = bool(reaction_data.get("has_more"))

            logger.debug(
                "互动页检查: dyn=%s page=%s items=%s has_more=%s cred=%s",
                _short_dyn_id(dyn_id),
                page,
                len(items),
                has_more,
                cred_name,
            )

            for item in items:
                mid = str(item.get("mid", ""))
                if mid not in target_uids_str:
                    continue

                action_text = item.get("action", "")
                if action_text not in ("赞了", "转发了"):
                    continue

                events.append(
                    {
                        "target_uid": int(mid),
                        "target_name": item.get("name") or "",
                        "event_type": "like" if action_text == "赞了" else "repost",
                        "action_text": action_text,
                        "action_desc": item.get("desc") or "",
                        "raw": {
                            "mid": item.get("mid"),
                            "name": item.get("name"),
                            "action": item.get("action"),
                            "desc": item.get("desc") or "",
                        },
                    }
                )

            if not has_more:
                break

            offset = reaction_data.get("offset", "")
            if not offset:
                break
            if page < max_pages and page_delay > 0:
                await asyncio.sleep(page_delay)

        elapsed = time.time() - start_time
        stats = {
            "pages": pages_fetched,
            "items": scanned,
            "hits": len(events),
            "has_more_after_limit": has_more and pages_fetched >= max_pages,
            "elapsed": elapsed,
        }
        logger.debug(
            "互动检查完成: dyn=%s cred=%s pages=%s items=%s hits=%s elapsed=%.2fs",
            _short_dyn_id(dyn_id),
            cred_name,
            pages_fetched,
            scanned,
            len(events),
            elapsed,
        )
        return events, stats

    async def find_target_comments(
        self,
        dyn_id: str,
        target_uids: list[int],
        credential: Credential,
        cred_name: str,
        max_pages: int,
        page_delay: float,
        max_sub_pages: int = 0,
        sub_page_size: int = 10,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        start_time = time.time()
        dyn = dynamic.Dynamic(int(dyn_id), credential=credential)
        target_uids_str = {str(uid) for uid in target_uids}
        events: list[dict[str, Any]] = []
        seen_comment_ids: set[str] = set()
        pages_fetched = 0
        replies_scanned = 0
        inline_sub_replies_scanned = 0
        sub_roots_checked = 0
        sub_pages_fetched = 0
        sub_replies_scanned = 0

        rid_str, comment_type = await self._get_comment_meta(dyn, dyn_id)
        if not rid_str or not comment_type:
            logger.info("动态无可用评论区信息: dyn=%s cred=%s", _short_dyn_id(dyn_id), cred_name)
            return events, {
                "pages": 0,
                "items": 0,
                "hits": 0,
                "elapsed": time.time() - start_time,
                "rid": rid_str,
                "comment_type": comment_type,
            }

        comment_resource_type = comment.CommentResourceType(int(comment_type))
        sub_page_size = min(max(1, int(sub_page_size)), 20)

        for page_index in range(1, max_pages + 1):
            comments_data = await comment.get_comments(
                oid=int(rid_str),
                type_=comment_resource_type,
                page_index=page_index,
                credential=credential,
            )
            replies = comments_data.get("replies") or []
            pages_fetched += 1
            replies_scanned += len(replies)

            logger.debug(
                "评论页检查: dyn=%s rid=%s type=%s page=%s replies=%s cred=%s",
                _short_dyn_id(dyn_id),
                rid_str,
                comment_type,
                page_index,
                len(replies),
                cred_name,
            )

            for reply in replies:
                root_rpid = _reply_rpid(reply)
                _append_target_comment_event(
                    events,
                    seen_comment_ids,
                    reply,
                    target_uids_str,
                    comment_level="root",
                    root_rpid=root_rpid,
                )

                inline_sub_replies = reply.get("replies") or []
                inline_sub_replies_scanned += len(inline_sub_replies)
                for sub_reply in inline_sub_replies:
                    _append_target_comment_event(
                        events,
                        seen_comment_ids,
                        sub_reply,
                        target_uids_str,
                        comment_level="sub",
                        root_rpid=root_rpid,
                    )

                if max_sub_pages <= 0 or not root_rpid or not _has_sub_replies(reply, inline_sub_replies):
                    continue

                sub_roots_checked += 1
                sub_comment = comment.Comment(
                    oid=int(rid_str),
                    type_=comment_resource_type,
                    rpid=int(root_rpid),
                    credential=credential,
                )
                for sub_page_index in range(1, max_sub_pages + 1):
                    sub_comments_data = await sub_comment.get_sub_comments(
                        page_index=sub_page_index,
                        page_size=sub_page_size,
                    )
                    sub_replies = sub_comments_data.get("replies") or []
                    sub_pages_fetched += 1
                    sub_replies_scanned += len(sub_replies)

                    logger.debug(
                        "子评论页检查: dyn=%s root=%s page=%s replies=%s cred=%s",
                        _short_dyn_id(dyn_id),
                        root_rpid,
                        sub_page_index,
                        len(sub_replies),
                        cred_name,
                    )

                    for sub_reply in sub_replies:
                        _append_target_comment_event(
                            events,
                            seen_comment_ids,
                            sub_reply,
                            target_uids_str,
                            comment_level="sub",
                            root_rpid=root_rpid,
                        )

                    if len(sub_replies) < sub_page_size or sub_page_index >= max_sub_pages:
                        break
                    if page_delay > 0:
                        await asyncio.sleep(page_delay)

            if not replies or page_index >= max_pages:
                break
            if page_delay > 0:
                await asyncio.sleep(page_delay)

        elapsed = time.time() - start_time
        stats = {
            "pages": pages_fetched,
            "items": replies_scanned,
            "inline_sub_items": inline_sub_replies_scanned,
            "sub_roots": sub_roots_checked,
            "sub_pages": sub_pages_fetched,
            "sub_items": sub_replies_scanned,
            "hits": len(events),
            "elapsed": elapsed,
            "rid": rid_str,
            "comment_type": comment_type,
        }
        logger.debug(
            "评论检查完成: dyn=%s cred=%s rid=%s type=%s pages=%s replies=%s sub_pages=%s sub_replies=%s hits=%s elapsed=%.2fs",
            _short_dyn_id(dyn_id),
            cred_name,
            rid_str,
            comment_type,
            pages_fetched,
            replies_scanned,
            sub_pages_fetched,
            sub_replies_scanned,
            len(events),
            elapsed,
        )
        return events, stats

    async def _get_comment_meta(self, dyn: dynamic.Dynamic, dyn_id: str) -> tuple[str, int | None]:
        cached = self._comment_meta_cache.get(str(dyn_id))
        if cached:
            self._comment_meta_cache.move_to_end(str(dyn_id))
            return cached

        info = await dyn.get_info()
        basic = info.get("item", {}).get("basic", {})
        rid_str = str(basic.get("rid_str") or "")
        comment_type_raw = basic.get("comment_type")
        try:
            comment_type = int(comment_type_raw)
        except (TypeError, ValueError):
            comment_type = None

        if rid_str and comment_type and self._comment_meta_cache_size > 0:
            cache_key = str(dyn_id)
            self._comment_meta_cache[cache_key] = (rid_str, comment_type)
            self._comment_meta_cache.move_to_end(cache_key)
            while len(self._comment_meta_cache) > self._comment_meta_cache_size:
                self._comment_meta_cache.popitem(last=False)
        return rid_str, comment_type


def _reply_mid(reply: dict[str, Any]) -> Any:
    return reply.get("mid") or reply.get("member", {}).get("mid")


def _dynamic_key(dyn_item: dict[str, Any]) -> str:
    return str(dyn_item.get("id_str") or dyn_item.get("id") or "")


def _reply_rpid(reply: dict[str, Any]) -> str:
    return str(reply.get("rpid_str") or reply.get("rpid") or "")


def _reply_root(reply: dict[str, Any]) -> str:
    return str(reply.get("root") or "")


def _reply_parent(reply: dict[str, Any]) -> str:
    return str(reply.get("parent") or "")


def _reply_content(reply: dict[str, Any]) -> str:
    content = reply.get("content") or {}
    return str(content.get("message") or "")


def _has_sub_replies(reply: dict[str, Any], inline_sub_replies: list[dict[str, Any]]) -> bool:
    if inline_sub_replies:
        return True
    try:
        return int(reply.get("rcount") or 0) > 0
    except (TypeError, ValueError):
        return bool(reply.get("rcount"))


def _append_target_comment_event(
    events: list[dict[str, Any]],
    seen_comment_ids: set[str],
    reply: dict[str, Any],
    target_uids_str: set[str],
    comment_level: str,
    root_rpid: str = "",
) -> None:
    comment_id = _reply_rpid(reply)
    dedupe_key = comment_id or f"{comment_level}:{_reply_mid(reply)}:{reply.get('ctime')}:{_reply_content(reply)}"
    if dedupe_key in seen_comment_ids:
        return
    seen_comment_ids.add(dedupe_key)

    mid = _reply_mid(reply)
    if str(mid) not in target_uids_str:
        return

    ctime = reply.get("ctime")
    root = _reply_root(reply) or root_rpid
    parent = _reply_parent(reply)
    member = reply.get("member") or {}
    avatar_url = member.get("avatar") or ""
    events.append(
        {
            "target_uid": int(mid),
            "target_name": member.get("uname") or "",
            "avatar_url": avatar_url,
            "event_type": "comment",
            "comment_level": comment_level,
            "comment_id": comment_id,
            "root_comment_id": root,
            "parent_comment_id": parent,
            "commented_at": _format_timestamp(ctime) if ctime else "",
            "content": _reply_content(reply),
            "raw": {
                "rpid": comment_id,
                "root": root,
                "parent": parent,
                "ctime": ctime,
                "comment_level": comment_level,
                "avatar_url": avatar_url,
                "emote": (reply.get("content") or {}).get("emote") or {},
                "pictures": (reply.get("content") or {}).get("pictures") or [],
            },
        }
    )


def _format_timestamp(value: Any) -> str:
    return format_china_timestamp(value)


def _short_dyn_id(dyn_id: str) -> str:
    return f"{dyn_id[:12]}.." if len(dyn_id) > 12 else dyn_id
