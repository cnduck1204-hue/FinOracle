from datetime import UTC, date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import DeclarativeBase

try:
    _BUSINESS_TZ: timezone | ZoneInfo = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    _BUSINESS_TZ = timezone(timedelta(hours=8))


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    """MySQL DATETIME 按 UTC 存储；响应模型负责补回 UTC 时区标识。"""
    return datetime.now(UTC).replace(tzinfo=None)


def business_today() -> date:
    """返回中国金融监管业务日（Asia/Shanghai）的当前日期。"""
    return datetime.now(_BUSINESS_TZ).date()
