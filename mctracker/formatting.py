"""Formato legible de fechas, duraciones y estados."""

from __future__ import annotations

import time
from datetime import datetime, timezone


def fmt_ts(ts: int | None, *, utc: bool = False, seconds: bool = False) -> str:
    """Formatea un timestamp Unix en hora local (o UTC) legible."""
    if ts is None:
        return "—"
    tz = timezone.utc if utc else None
    dt = datetime.fromtimestamp(int(ts), tz=tz).astimezone(tz) if utc else datetime.fromtimestamp(int(ts))
    return dt.strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M")


def fmt_iso(ts: int | None, *, utc: bool = True) -> str | None:
    """Formatea un timestamp como ISO 8601 (UTC por defecto)."""
    if ts is None:
        return None
    tz = timezone.utc if utc else None
    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(tz)
    return dt.isoformat(timespec="seconds")


def fmt_ago(ts: int | None, *, now: int | None = None) -> str:
    """Devuelve 'hace 2 min', 'hace 3 h', etc."""
    if ts is None:
        return "—"
    now = int(time.time()) if now is None else now
    delta = max(0, now - int(ts))
    if delta < 10:
        return "ahora mismo"
    if delta < 60:
        return f"hace {delta} s"
    minutes = delta // 60
    if minutes < 60:
        return f"hace {minutes} min"
    hours = minutes // 60
    if hours < 24:
        return f"hace {hours} h"
    days = hours // 24
    return f"hace {days} d"


def fmt_duration(seconds: int | float | None) -> str:
    """Duración compacta: '45 s', '12 min', '3 h 5 min', '2 d 4 h'."""
    if seconds is None:
        return "—"
    total = int(max(0, seconds))
    if total < 60:
        return f"{total} s"
    minutes, _ = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h" if hours else f"{days} d"


def fmt_seconds(seconds: int | float | None) -> str:
    """Duración exacta con un decimal: '1.8 s'."""
    if seconds is None:
        return "—"
    return f"{max(0.0, float(seconds)):.1f} s"


def fmt_interval(seconds: float) -> str:
    """'120 s' -> '2 min' cuando es exacto; si no, '90 s'."""
    total = int(round(seconds))
    if total >= 60 and total % 60 == 0:
        return f"{total // 60} min"
    return f"{total} s"
