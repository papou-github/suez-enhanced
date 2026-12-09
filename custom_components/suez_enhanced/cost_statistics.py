"""Independent annual cost statistics for the Energy dashboard.

Rebuild the contiguous verified prefix to support corrected tariffs/readings.
Never alter consumption statistics or invent a cost for a missing day.
"""
from datetime import date, timedelta
from math import isfinite

from homeassistant.components.recorder.models import StatisticData, StatisticMeanType, StatisticMetaData
from homeassistant.components.recorder.statistics import async_add_external_statistics

from .history import local_midnight_utc


def build_cost_statistics(readings, year, cutoff, tariff):
    """Include a zero baseline so the first day's cost is counted."""
    day = date(year, 1, 1)
    if cutoff < day or day not in readings:
        return []
    total = 0.0
    rows = [StatisticData(start=local_midnight_utc(day - timedelta(days=1)), state=0.0, sum=0.0)]
    while day <= cutoff and day in readings:
        liters = readings[day]
        price = tariff.price(day)
        if not isfinite(liters) or liters < 0 or not isfinite(price) or price < 0:
            raise ValueError(f"Invalid cost input for {day}")
        total += liters / 1000 * price
        rows.append(StatisticData(start=local_midnight_utc(day), state=total, sum=total))
        day += timedelta(days=1)
    return rows


def async_sync_cost_statistics(hass, counter, readings, today, tariff):
    """Queue deterministic annual statistics, using the existing J-2 cutoff."""
    if not str(counter).isdecimal():
        raise ValueError("Invalid meter ID")
    year = today.year
    rows = build_cost_statistics(readings, year, today - timedelta(days=2), tariff)
    if not rows:
        return
    statistic_id = f"suez_enhanced:{counter}_cost_{year}"
    metadata = StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"SUEZ estimated water cost {counter} ({year})",
        source="suez_enhanced",
        statistic_id=statistic_id,
        unit_class=None,
        unit_of_measurement="EUR",
    )
    async_add_external_statistics(hass, metadata, rows)
