from __future__ import annotations

import json
import logging
from pathlib import Path

from bilibili_api import Credential


logger = logging.getLogger(__name__)


class CredentialManager:
    """Load Bilibili credentials and rotate them when multiple files exist."""

    def __init__(self, creds_dir: str | Path, use_multi_credential: bool = True):
        self.creds_dir = Path(creds_dir)
        self.use_multi_credential = use_multi_credential
        self.credentials: list[dict[str, object]] = []
        self.current_index = 0
        self.load_all_credentials()

    def load_all_credentials(self) -> None:
        if not self.creds_dir.exists():
            raise FileNotFoundError(f"凭据目录不存在: {self.creds_dir}")

        json_files = sorted(self.creds_dir.glob("*.json"))
        if not json_files:
            raise FileNotFoundError(f"凭据目录为空: {self.creds_dir}")

        for cred_file in json_files:
            try:
                credential = self._load_credential(cred_file)
            except Exception as exc:
                logger.warning("加载凭据失败 %s: %s", cred_file.name, exc)
                continue

            self.credentials.append(
                {
                    "file": cred_file.name,
                    "cred": credential,
                    "use_count": 0,
                }
            )
            logger.info("已加载凭据: %s", cred_file.name)

        if not self.credentials:
            raise RuntimeError("没有有效的凭据文件")

    @staticmethod
    def _load_credential(cred_file: Path) -> Credential:
        data = json.loads(cred_file.read_text(encoding="utf-8"))
        cookies = data.get("cookies", {})
        sessdata = cookies.get("SESSDATA") or data.get("sessdata")
        bili_jct = cookies.get("bili_jct") or data.get("bili_jct")
        dedeuserid = cookies.get("DedeUserID") or data.get("dedeuserid")

        if not sessdata or not bili_jct:
            raise ValueError("缺少 SESSDATA 或 bili_jct")

        return Credential(
            sessdata=sessdata,
            bili_jct=bili_jct,
            buvid3=cookies.get("buvid3") or data.get("buvid3"),
            buvid4=cookies.get("buvid4") or data.get("buvid4"),
            dedeuserid=dedeuserid,
            ac_time_value=cookies.get("ac_time_value") or data.get("ac_time_value"),
        )

    def get_credential(self) -> tuple[Credential, str]:
        if not self.use_multi_credential or len(self.credentials) == 1:
            cred_info = self.credentials[0]
        else:
            cred_info = self.credentials[self.current_index]
            self.current_index = (self.current_index + 1) % len(self.credentials)

        cred_info["use_count"] = int(cred_info["use_count"]) + 1
        return cred_info["cred"], str(cred_info["file"])

    def get_stats(self) -> list[tuple[str, int]]:
        return [(str(c["file"]), int(c["use_count"])) for c in self.credentials]
