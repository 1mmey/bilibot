from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


CHINA_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
DISPLAY_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def now_china_time() -> str:
    return datetime.now(CHINA_TZ).strftime(DISPLAY_TIME_FORMAT)


def format_china_timestamp(value: Any) -> str:
    try:
        return datetime.fromtimestamp(int(value), tz=CHINA_TZ).strftime(DISPLAY_TIME_FORMAT)
    except Exception:
        return str(value)


def format_china_datetime(timestamp: float, datefmt: str | None = None) -> str:
    date_format = datefmt or DISPLAY_TIME_FORMAT
    return datetime.fromtimestamp(timestamp, tz=CHINA_TZ).strftime(date_format)
