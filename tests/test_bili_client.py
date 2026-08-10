from __future__ import annotations

import asyncio
import types

import bili_client
from bili_client import BiliTopicClient, _append_target_comment_event


class FakeDynamic:
    def __init__(self, rid: str):
        self.rid = rid
        self.calls = 0

    async def get_info(self):
        self.calls += 1
        return {"item": {"basic": {"rid_str": self.rid, "comment_type": 17}}}


def test_comment_meta_cache_is_lru_bounded() -> None:
    async def run() -> None:
        client = BiliTopicClient(comment_meta_cache_size=2)
        first = FakeDynamic("101")
        second = FakeDynamic("102")
        third = FakeDynamic("103")

        assert await client._get_comment_meta(first, "1") == ("101", 17)
        assert await client._get_comment_meta(second, "2") == ("102", 17)
        assert await client._get_comment_meta(first, "1") == ("101", 17)
        assert first.calls == 1

        assert await client._get_comment_meta(third, "3") == ("103", 17)
        assert list(client._comment_meta_cache) == ["1", "3"]

    asyncio.run(run())


def test_comment_event_keeps_avatar_for_screenshot_fallback() -> None:
    events = []
    _append_target_comment_event(
        events=events,
        seen_comment_ids=set(),
        reply={
            "rpid": 123,
            "ctime": 1784480523,
            "member": {
                "mid": "42",
                "uname": "tester",
                "avatar": "https://i0.hdslb.com/avatar.png",
            },
            "content": {"message": "hello"},
        },
        target_uids_str={"42"},
        comment_level="root",
    )

    assert len(events) == 1
    assert events[0]["avatar_url"] == "https://i0.hdslb.com/avatar.png"
    assert events[0]["raw"]["avatar_url"] == "https://i0.hdslb.com/avatar.png"


def test_reaction_page_delay_only_applies_before_another_page(monkeypatch) -> None:
    sleeps = []

    class FakeDynamic:
        async def get_reaction(self, offset=""):
            return {"items": [], "has_more": True, "offset": "next"}

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(bili_client.dynamic, "Dynamic", lambda *args, **kwargs: FakeDynamic())
    monkeypatch.setattr(bili_client.asyncio, "sleep", fake_sleep)

    async def run(max_pages: int) -> None:
        client = BiliTopicClient()
        await client.find_target_reactions(
            dyn_id="1",
            target_uids=[1],
            credential=object(),
            cred_name="test",
            max_pages=max_pages,
            page_delay=0.5,
        )

    asyncio.run(run(max_pages=1))
    assert sleeps == []

    asyncio.run(run(max_pages=2))
    assert sleeps == [0.5]


def test_comment_page_delay_is_not_paid_after_final_page(monkeypatch) -> None:
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    async def fake_get_comments(**kwargs):
        return {
            "replies": [
                {
                    "rpid": 1,
                    "mid": 2,
                    "rcount": 0,
                    "member": {"mid": "2"},
                    "content": {"message": "hello"},
                }
            ]
        }

    async def fake_comment_meta(*args, **kwargs):
        return "1", 17

    monkeypatch.setattr(bili_client.dynamic, "Dynamic", lambda *args, **kwargs: object())
    monkeypatch.setattr(bili_client.comment, "CommentResourceType", lambda value: value)
    monkeypatch.setattr(bili_client.comment, "get_comments", fake_get_comments)
    monkeypatch.setattr(bili_client.asyncio, "sleep", fake_sleep)

    async def run() -> None:
        client = BiliTopicClient()
        client._get_comment_meta = types.MethodType(fake_comment_meta, client)
        await client.find_target_comments(
            dyn_id="1",
            target_uids=[2],
            credential=object(),
            cred_name="test",
            max_pages=1,
            max_sub_pages=1,
            sub_page_size=10,
            page_delay=0.5,
        )

    asyncio.run(run())
    assert sleeps == []
