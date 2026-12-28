"""Opt-in, rate-limited discovery of SUEZ history before Recorder's first day."""
from __future__ import annotations

import asyncio
from datetime import date, timedelta
from homeassistant.util import dt as dt_util
import logging

from pysuez.suez_client import SuezClient

from .api_client import async_fetch_daily, api_error_reason

from .const import CONF_COUNTER_ID
from .historical_archive import HistoricalArchive
from .recorder_history import async_recorder_daily_readings

_LOGGER = logging.getLogger(__name__)
WINDOW = 14
PAUSE = 300
MAX_YEARS = 5
EMPTY_LIMIT = 4
RETRY_SECONDS = 3600


async def async_discover_older_history(hass, entry, api_ready: asyncio.Event) -> None:
    """Archive older API readings without ever changing legacy Recorder statistics.

    Disabled by default until integration testing confirms SUEZ API behavior.
    """
    if entry.options.get("older_history_import_enabled", False) is not True:
        return
    await asyncio.sleep(60)
    counter = str(entry.data[CONF_COUNTER_ID])
    archive = HistoricalArchive(hass, entry.entry_id, counter)
    today = dt_util.now().date()
    first = None
    for year in range(today.year - MAX_YEARS, today.year + 1):
        readings = await async_recorder_daily_readings(hass, counter, year)
        if readings:
            candidate = min(r.day for r in readings)
            first = min(first, candidate) if first is not None else candidate
    if first is None:
        _LOGGER.warning("SUEZ older-history discovery skipped: no Recorder anchor")
        return
    floor = today - timedelta(days=365 * MAX_YEARS)
    stored = await archive.load()
    end = date.fromisoformat(stored["cursor"]) - timedelta(days=1) if stored["cursor"] else first - timedelta(days=1)
    empty = stored["empty_windows"]
    while end >= floor and empty < EMPTY_LIMIT:
        if entry.options.get("older_history_import_enabled", False) is not True:
            return
        await api_ready.wait()
        start = max(floor, end - timedelta(days=WINDOW - 1))
        failed = False
        try:
            client = SuezClient(entry.data["username"], entry.data["password"], entry.data[CONF_COUNTER_ID])
            measures = await async_fetch_daily(client, start - timedelta(days=1), end)
            if not api_ready.is_set():
                continue
            if measures is None or not isinstance(measures, (list, tuple)):
                raise ValueError("Invalid SUEZ historical API response")
            # Only commit after a successful API response. An empty response
            # advances the checkpoint but never means 'all history exhausted'.
            valid = [m for m in measures if getattr(m, "volume", None) is not None and start <= m.date <= end]
            stored = await archive.save_window(start, end, valid)
            empty = stored["empty_windows"]
            _LOGGER.info("SUEZ historical archive scanned %s..%s: %d readings", start, end, len(valid))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _LOGGER.warning("SUEZ older-history discovery retry scheduled at %s (%s)", start, api_error_reason(exc))
            failed = True
        if failed:
            await asyncio.sleep(RETRY_SECONDS)
            continue
        end = start - timedelta(days=1)
        await asyncio.sleep(PAUSE)
    if empty >= EMPTY_LIMIT:
        _LOGGER.info("SUEZ older-history discovery stopped after %d empty windows; availability unconfirmed", empty)
