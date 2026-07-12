from __future__ import annotations

import asyncio

from notifier import OneBotNotifier


class FakeResponse:
    def __init__(self, text: str, status: int = 200):
        self._text = text
        self.status = status

    async def text(self) -> str:
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FakeSession:
    response = FakeResponse('{}')

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, *args, **kwargs):
        return self.response


class FakeAiohttp:
    ClientSession = FakeSession

    class ClientTimeout:
        def __init__(self, total: int):
            self.total = total


def send_fake_response(text: str, status: int = 200):
    FakeSession.response = FakeResponse(text, status)
    notifier = OneBotNotifier(True, "http://127.0.0.1:3000", "private", 1)
    return asyncio.run(notifier._post_payload(FakeAiohttp, "/send_private_msg", {}, {}, "test"))


def test_standard_onebot_success_response_is_accepted() -> None:
    result = send_fake_response('{"status":"ok","retcode":0,"data":{"message_id":123}}')

    assert result.success is True
    assert result.message_id == 123


def test_onebot_success_with_only_one_standard_marker_is_accepted() -> None:
    assert send_fake_response('{"retcode":0,"data":{}}').success is True
    assert send_fake_response('{"status":"ok","data":{}}').success is True


def test_non_json_http_200_is_rejected() -> None:
    result = send_fake_response("not-json")

    assert result.success is False
    assert "不是有效 JSON" in result.error


def test_empty_json_object_is_not_treated_as_success() -> None:
    result = send_fake_response("{}")

    assert result.success is False


def test_explicit_onebot_failure_is_rejected() -> None:
    result = send_fake_response('{"status":"failed","retcode":100,"message":"offline"}')

    assert result.success is False
