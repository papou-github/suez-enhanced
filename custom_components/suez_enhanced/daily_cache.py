"""Persistent, date-scoped cache for SUEZ daily API telemetry."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from types import SimpleNamespace

from homeassistant.helpers.storage import Store

from .history import PARIS, daily_readings

STORAGE_VERSION = 1


@dataclass
class CachedTelemetry:
    day: date
    readings: list
    fetched_at: datetime | None = None


def validated_telemetry(measures, today):
    """Normalize and validate a bounded response before replacing good data."""
    if not isinstance(measures, (list, tuple)) or len(measures) > 40:
        raise ValueError("Invalid SUEZ daily response")
    rows = []
    for measure in measures:
        day = measure.date
        if isinstance(day, datetime):
            day = day.astimezone(PARIS).date() if day.tzinfo else day.date()
        if not isinstance(day, date) or day > today:
            raise ValueError("Invalid SUEZ telemetry date")
        for value in (measure.volume, measure.index):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not isfinite(value) or value < 0
            ):
                raise ValueError("Invalid SUEZ telemetry value")
        rows.append(SimpleNamespace(date=day, volume=measure.volume, index=measure.index))
    daily_readings(rows)
    if not any(row.index is not None for row in rows):
        raise ValueError("No valid SUEZ meter index returned")
    return rows


class DailyTelemetryCache:
    def __init__(self, hass, entry_id: str, counter_id: str):
        self._store = Store(hass, STORAGE_VERSION, f"suez_enhanced_daily_{entry_id}")
        self._counter_id = str(counter_id)

    async def async_load_latest(self, today: date) -> CachedTelemetry | None:
        """Read the last valid snapshot, even after its original day."""
        payload = await self._store.async_load()
        if not isinstance(payload, dict) or payload.get("counter_id") != self._counter_id:
            return None
        try:
            day = date.fromisoformat(payload["day"])
            if day > today:
                return None
            rows = payload["readings"]
            if not isinstance(rows, list) or len(rows) > 40:
                return None
            measures = [
                SimpleNamespace(date=date.fromisoformat(row["date"]),
                                volume=row["volume"], index=row["index"])
                for row in rows
            ]
            measures = validated_telemetry(measures, day)
            fetched_at = None
            if payload.get("fetched_at"):
                try:
                    candidate = datetime.fromisoformat(payload["fetched_at"])
                    if candidate.tzinfo is not None and candidate.astimezone(PARIS).date() <= today:
                        fetched_at = candidate
                except (ValueError, TypeError):
                    pass
            return CachedTelemetry(day, measures, fetched_at)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return None

    async def async_load(self, today: date):
        """Keep date-scoped cache semantics for normal polling."""
        snapshot = await self.async_load_latest(today)
        return snapshot.readings if snapshot and snapshot.day == today else None

    async def async_save(self, today: date, measures, fetched_at=None) -> None:
        readings = validated_telemetry(measures, today)
        payload = {
            "counter_id": self._counter_id,
            "day": today.isoformat(),
            "readings": [
                {"date": m.date.isoformat(), "volume": m.volume, "index": m.index}
                for m in readings
            ],
        }
        if fetched_at is not None:
            payload["fetched_at"] = fetched_at.isoformat()
        await self._store.async_save(payload)
