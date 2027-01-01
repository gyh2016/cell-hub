"""Timezone validation and consistent ISO-8601 timestamp formatting for UI & Feishu notifications."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Shanghai"

COMMON_TIMEZONES: list[dict[str, str]] = [
    {"id": "Pacific/Midway", "label": "UTC-11 中途岛 / 美属萨摩亚"},
    {"id": "Pacific/Honolulu", "label": "UTC-10 夏威夷"},
    {"id": "America/Anchorage", "label": "UTC-9 阿拉斯加"},
    {"id": "America/Los_Angeles", "label": "UTC-8 美国西部 / 温哥华"},
    {"id": "America/Denver", "label": "UTC-7 美国山地 / 卡尔加里"},
    {"id": "America/Chicago", "label": "UTC-6 美国中部 / 墨西哥城"},
    {"id": "America/New_York", "label": "UTC-5 美国东部 / 多伦多"},
    {"id": "America/Halifax", "label": "UTC-4 加拿大大西洋 / 智利"},
    {"id": "America/Sao_Paulo", "label": "UTC-3 巴西 / 阿根廷"},
    {"id": "Atlantic/South_Georgia", "label": "UTC-2 南乔治亚"},
    {"id": "Atlantic/Azores", "label": "UTC-1 亚速尔 / 佛得角"},
    {"id": "UTC", "label": "UTC+0 协调世界时"},
    {"id": "Europe/London", "label": "UTC+0 英国 / 葡萄牙 / 爱尔兰"},
    {"id": "Europe/Berlin", "label": "UTC+1 德国 / 法国 / 意大利 / 西班牙"},
    {"id": "Europe/Athens", "label": "UTC+2 希腊 / 芬兰 / 南非 / 埃及"},
    {"id": "Europe/Moscow", "label": "UTC+3 俄罗斯(莫斯科) / 土耳其 / 沙特"},
    {"id": "Asia/Dubai", "label": "UTC+4 阿联酋(迪拜) / 阿曼"},
    {"id": "Asia/Karachi", "label": "UTC+5 巴基斯坦 / 乌兹别克斯坦"},
    {"id": "Asia/Kolkata", "label": "UTC+5:30 印度 / 斯里兰卡"},
    {"id": "Asia/Dhaka", "label": "UTC+6 孟加拉 / 哈萨克斯坦"},
    {"id": "Asia/Bangkok", "label": "UTC+7 泰国 / 越南 / 印尼西部"},
    {"id": "Asia/Shanghai", "label": "UTC+8 中国 / 新加坡 / 马来西亚 / 菲律宾"},
    {"id": "Asia/Tokyo", "label": "UTC+9 日本 / 韩国"},
    {"id": "Australia/Sydney", "label": "UTC+10 澳大利亚东部 / 关岛"},
    {"id": "Pacific/Noumea", "label": "UTC+11 所罗门群岛 / 新喀里多尼亚"},
    {"id": "Pacific/Auckland", "label": "UTC+12 新西兰 / 斐济"},
    {"id": "Pacific/Tongatapu", "label": "UTC+13 汤加 / 萨摩亚"},
    {"id": "Pacific/Kiritimati", "label": "UTC+14 基里巴斯"},
]


def is_valid_timezone(tz_name: str) -> bool:
    if not tz_name or not tz_name.strip():
        return False
    try:
        ZoneInfo(tz_name.strip())
        return True
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return False


def resolve_timezone(tz_name: str | None) -> ZoneInfo:
    candidate = (tz_name or "").strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def format_offset_tag(dt: datetime) -> str:
    """Format a timezone-aware datetime's UTC offset as e.g. 'UTC+8', 'UTC+5:30', 'UTC-5', or 'UTC'."""
    offset = dt.utcoffset()
    if offset is None:
        return "UTC"
    total_min = int(offset.total_seconds() // 60)
    if total_min == 0:
        return "UTC"
    sign = "+" if total_min > 0 else "-"
    total_min = abs(total_min)
    hours, mins = divmod(total_min, 60)
    return f"UTC{sign}{hours}:{mins:02d}" if mins else f"UTC{sign}{hours}"


def format_iso_in_timezone(
    iso_str: str | None,
    tz_name: str | None = None,
    *,
    include_tz: bool = False,
) -> str:
    """Parse an ISO-8601 timestamp and format it in the configured IANA timezone."""
    if not iso_str:
        return "--"
    raw = str(iso_str).strip()
    if not raw:
        return "--"
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        target = dt.astimezone(resolve_timezone(tz_name))
        base = target.strftime("%Y-%m-%d %H:%M:%S")
        return f"{base} ({format_offset_tag(target)})" if include_tz else base
    except Exception:
        return raw


def get_timezone_offset_tag(iso_str: str | None, tz_name: str | None = None) -> str:
    """Return the offset label (e.g. 'UTC+8') for a given ISO timestamp in tz_name."""
    tz = resolve_timezone(tz_name)
    try:
        if iso_str:
            raw = str(iso_str).strip()
            normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            dt = datetime.fromisoformat(normalized)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return format_offset_tag(dt.astimezone(tz))
    except Exception:
        pass
    return format_offset_tag(datetime.now(tz))
