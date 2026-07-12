from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


@dataclass
class NotificationResult:
    success: bool
    message_id: Any = None
    error: str = ""
    attempt: str = ""

    def __bool__(self) -> bool:
        return self.success


class OneBotNotifier:
    """Small OneBot HTTP client for QQ notifications."""

    def __init__(
        self,
        enabled: bool,
        http_url: str,
        target_type: str,
        target_id: int,
        access_token: str = "",
        timeout: int = 20,
    ):
        self.enabled = enabled
        self.http_url = http_url.rstrip("/")
        self.target_type = target_type
        self.target_id = target_id
        self.access_token = access_token
        self.timeout = timeout

    async def send(self, message: str, image_path: str | Path | None = None) -> NotificationResult:
        if not self.enabled:
            logger.debug("OneBot 推送未启用，跳过发送")
            return NotificationResult(False, error="OneBot 推送未启用", attempt="skip")
        if not self.target_id:
            logger.warning("OneBot 推送已启用但目标 ID 为空，跳过发送")
            return NotificationResult(False, error="OneBot 目标 ID 为空", attempt="skip")

        try:
            import aiohttp
        except ImportError:
            logger.warning("缺少 aiohttp，无法发送 OneBot 推送")
            return NotificationResult(False, error="缺少 aiohttp", attempt="import")

        headers: dict[str, str] = {}
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"

        if image_path:
            image_error = ""
            try:
                endpoint, payload = self._build_payload(message, image_path)
            except OSError as exc:
                image_error = f"图片读取失败: {exc}"
                logger.warning("OneBot 图片读取失败，改发纯文字通知: image=%s error=%s", image_path, exc)
            else:
                image_result = await self._post_payload(aiohttp, endpoint, payload, headers, attempt="图文") if endpoint else NotificationResult(False, error="OneBot endpoint 为空", attempt="图文")
                if image_result:
                    return image_result
                image_error = image_result.error
                logger.warning("OneBot 图文推送失败，尝试纯文字兜底: image=%s", image_path)

            fallback_message = f"{message}\n截图文件: {Path(image_path)}\n图片发送失败，已改发文字通知。"
            endpoint, payload = self._build_payload(fallback_message)
            fallback_result = await self._post_payload(aiohttp, endpoint, payload, headers, attempt="纯文字兜底") if endpoint else NotificationResult(False, error="OneBot endpoint 为空", attempt="纯文字兜底")
            if fallback_result:
                return fallback_result
            if image_error:
                fallback_result.error = f"{image_error}; {fallback_result.error}"
            return fallback_result

        endpoint, payload = self._build_payload(message)
        if not endpoint:
            return NotificationResult(False, error="OneBot endpoint 为空", attempt="文字")

        return await self._post_payload(aiohttp, endpoint, payload, headers, attempt="文字")

    async def _post_payload(
        self,
        aiohttp: Any,
        endpoint: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        attempt: str,
    ) -> NotificationResult:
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
                        logger.warning("OneBot %s推送失败: http=%s body=%s", attempt, resp.status, text[:300])
                        return NotificationResult(False, error=f"http={resp.status} body={text[:300]}", attempt=attempt)

                    response = self._parse_json(text)
                    retcode = response.get("retcode")
                    status = response.get("status")
                    has_success_marker = retcode in (0, "0") or status == "ok"
                    if not has_success_marker or retcode not in (0, "0", None) or status not in ("ok", None):
                        logger.warning("OneBot %s推送返回异常: %s", attempt, response)
                        return NotificationResult(False, error=str(response), attempt=attempt)

                    message_id = response.get("data", {}).get("message_id")
                    logger.info("OneBot %s推送成功: target=%s:%s message_id=%s", attempt, self.target_type, self.target_id, message_id)
                    return NotificationResult(True, message_id=message_id, attempt=attempt)
        except Exception as exc:
            error = _format_exception(exc)
            logger.warning("OneBot %s推送异常: %s", attempt, error)
            return NotificationResult(False, error=error, attempt=attempt)

    def _build_payload(self, message: str, image_path: str | Path | None = None) -> tuple[str, dict[str, Any]]:
        onebot_message: Any = message
        if image_path:
            image_file = self._image_file_value(image_path)
            onebot_message = [
                {"type": "text", "data": {"text": f"{message}\n"}},
                {"type": "image", "data": {"file": image_file}},
            ]

        if self.target_type == "private":
            return "/send_private_msg", {"user_id": self.target_id, "message": onebot_message}
        if self.target_type == "group":
            return "/send_group_msg", {"group_id": self.target_id, "message": onebot_message}

        logger.warning("未知 OneBot 推送类型: %s", self.target_type)
        return "", {}

    @staticmethod
    def _image_file_value(image_path: str | Path) -> str:
        path = Path(image_path)
        data = path.read_bytes()
        encoded = base64.b64encode(data).decode("ascii")
        logger.debug("OneBot 图片已编码为 base64: image=%s bytes=%s", path, len(data))
        return f"base64://{encoded}"

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any]:
        import json

        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("OneBot 响应不是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("OneBot 响应 JSON 不是对象")
        return payload


def _format_exception(exc: BaseException) -> str:
    message = str(exc)
    return message if message else type(exc).__name__
