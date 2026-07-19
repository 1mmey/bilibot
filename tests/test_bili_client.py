from __future__ import annotations

import asyncio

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
