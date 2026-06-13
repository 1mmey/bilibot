from __future__ import annotations

import logging
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


class OneBotNotifier:
    """Small OneBot HTTP client for QQ notifications."""

    def __init__(
        self,
        enabled: bool,
        http_url: str,
        target_type: str,
        target_id: int,
        access_token: str = "",
        timeout: int = 5,
    ):
        self.enabled = enabled
        self.http_url = http_url.rstrip("/")
        self.target_type = target_type
        self.target_id = target_id
        self.access_token = access_token
        self.timeout = timeout

    async def send(self, message: str, image_path: str | Path | None = None) -> bool:
        if not self.enabled:
            logger.debug("OneBot 推送未启用，跳过发送")
            return False
        if not self.target_id:
            logger.warning("OneBot 推送已启用但目标 ID 为空，跳过发送")
            return False

        try:
            import aiohttp
        except ImportError:
            logger.warning("缺少 aiohttp，无法发送 OneBot 推送")
            return False

        endpoint, payload = self._build_payload(message, image_path)
        if not endpoint:
            return False

        headers: dict[str, str] = {}
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"

        url = f"{self.http_url}{endpoint}"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=self.timeout),
                ) as resp:
                    text = await resp.text()
                    if resp.status != 200:
                        logger.warning("OneBot 推送失败: http=%s body=%s", resp.status, text[:300])
                        return False

                    response = self._parse_json(text)
                    retcode = response.get("retcode")
                    status = response.get("status")
                    if retcode not in (0, None) or status not in ("ok", None):
                        logger.warning("OneBot 推送返回异常: %s", response)
                        return False

                    message_id = response.get("data", {}).get("message_id")
                    logger.info("OneBot 推送成功: target=%s:%s message_id=%s", self.target_type, self.target_id, message_id)
                    return True
        except Exception as exc:
            logger.warning("OneBot 推送异常: %s", exc)
            return False

    def _build_payload(self, message: str, image_path: str | Path | None = None) -> tuple[str, dict[str, Any]]:
        onebot_message: Any = message
        if image_path:
            image_uri = Path(image_path).resolve().as_uri()
            onebot_message = [
                {"type": "text", "data": {"text": f"{message}\n"}},
                {"type": "image", "data": {"file": image_uri}},
            ]

        if self.target_type == "private":
            return "/send_private_msg", {"user_id": self.target_id, "message": onebot_message}
        if self.target_type == "group":
            return "/send_group_msg", {"group_id": self.target_id, "message": onebot_message}

        logger.warning("未知 OneBot 推送类型: %s", self.target_type)
        return "", {}

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any]:
        import json

        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return {"status": "ok", "raw": text}
        return payload if isinstance(payload, dict) else {"status": "ok", "raw": payload}
