from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


class ActivityArchive:
    """Append-only JSONL archive for detected target-user activities."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load_event_ids(self) -> set[str]:
        if not self.path.exists():
            logger.info("活动留档文件不存在，将从空缓存启动: %s", self.path)
            return set()

        event_ids: set[str] = set()
        with self.path.open("r", encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError as exc:
                    logger.warning("活动留档第 %s 行不是合法 JSON，已跳过: %s", line_no, exc)
                    continue
                event_id = payload.get("event_id")
                if event_id:
                    event_ids.add(str(event_id))

        logger.info("已从活动留档加载历史事件: %s 条 | 文件: %s", len(event_ids), self.path)
        return event_ids

    def append(self, event: dict[str, Any]) -> None:
        payload = dict(event)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")

        logger.info(
            "活动留档已写入: event_id=%s type=%s path=%s",
            payload.get("event_id"),
            payload.get("event_type"),
            self.path,
        )
