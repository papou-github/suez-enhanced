"""SUEZ Enhanced integration."""
from datetime import date, timedelta
import asyncio
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from pysuez.suez_client import SuezClient

from .const import DOMAIN, PLATFORMS, CONF_COUNTER_ID
from .statistics_sync import async_continue_history, async_last_history_day
from .consumption import consumption_summary
from .cost_history import cost_history
from .cost_statistics import async_sync_cost_statistics
from .recorder_history import async_recorder_daily_readings, async_recorder_multi_year_summary
from .history import daily_readings
from .year_merge import merge_year_readings
from .tariffs import TariffSchedule
from .daily_cache import DailyTelemetryCache, validated_telemetry
from .api_client import async_fetch_daily, api_error_reason
from .poll_schedule import DEFAULT_RESUME_TIME, next_check
from .recent_reading import confirmed_yesterday, without_provisional_yesterday, without_unindexed_zeros
from .backfill import async_forward_backfill
from .older_history import async_discover_older_history
from .historical_archive import HistoricalArchive
from .full_history_statistics import async_sync_full_history

_LOGGER = logging.getLogger(__name__)
MAX_BACKFILL_DAYS = 365
FETCH_WINDOW_DAYS = 14


class SuezCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry):
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=timedelta(hours=6))
        self.entry = entry
        self.history_lock = asyncio.Lock()
        self.backfill_task = None
        self.older_history_task = None
        self.full_history_task = None
        self._multi_year_cache_day = None
        self._multi_year_cache = {}
        self._multi_year_archive_cursor = None
        self._multi_year_price = None
        self._archive = HistoricalArchive(hass, entry.entry_id, entry.data[CONF_COUNTER_ID])
        self._recent_cache_day = None
        self._recent_cache = None
        self._last_api_fetch = None
        self._cache_loaded = False
        self._api_available = None
        self._last_api_error = None
        self._api_ready = asyncio.Event()
        self._workers_ready = False
        self._persistent_cache = DailyTelemetryCache(hass, entry.entry_id, entry.data[CONF_COUNTER_ID])

    def _ensure_workers(self):
        """Restart bounded workers when a verified API connection is available."""
        if not self._workers_ready or not self._api_ready.is_set():
            return
        entry = self.entry
        if entry.options.get("history_sync_enabled", True) is True and (
            self.backfill_task is None or self.backfill_task.done()
        ):
            self.backfill_task = self.hass.async_create_background_task(
                async_forward_backfill(self.hass, entry, self.history_lock, self._api_ready),
                f"suez_enhanced_backfill_{entry.entry_id}",
            )
        if entry.options.get("older_history_import_enabled", False) is True:
            if self.older_history_task is None or self.older_history_task.done():
                self.older_history_task = self.hass.async_create_background_task(
                    _async_full_history_after_discovery(
                        self.hass, entry, self.history_lock, self._api_ready
                    ),
                    f"suez_enhanced_older_history_{entry.entry_id}",
                )

    async def _async_update_data(self):
        data = self.entry.data
        today = dt_util.now().date()
        target_day = today - timedelta(days=1)
        diagnostics = {
            "last_sync": None,
            "last_reading_day": None,
            "history_last_day": None,
            "history_pending_days": None,
            "history_status": "not_checked",
        }
        tariff = TariffSchedule(
            self.entry.options.get("price_per_m3", 0.0),
            self.entry.options.get("tariff_history", ""),
        )
        try:
            # Load the most recent validated snapshot even across a restart
            # or date rollover. Only a same-day confirmed snapshot suppresses
            # the usual primary API request.
            if not self._cache_loaded:
                self._cache_loaded = True
                try:
                    snapshot = await self._persistent_cache.async_load_latest(today)
                    if snapshot is not None:
                        self._recent_cache_day = snapshot.day
                        self._recent_cache = snapshot.readings
                        self._last_api_fetch = snapshot.fetched_at
                except Exception as exc:
                    _LOGGER.warning("SUEZ daily cache load failed: %s", type(exc).__name__)

            use_cache = (
                self._api_available is not False
                and self._recent_cache_day == today
                and self._recent_cache is not None
                and confirmed_yesterday(self._recent_cache, target_day) is not None
            )
            if not use_cache:
                self._api_ready.clear()
                try:
                    client = SuezClient(data["username"], data["password"], data[CONF_COUNTER_ID])
                    recent = validated_telemetry(
                        await async_fetch_daily(client, today - timedelta(days=35), today),
                        today,
                    )
                except Exception as exc:
                    reason = api_error_reason(exc)
                    if self._api_available is not False or self._last_api_error != reason:
                        _LOGGER.warning("SUEZ API unavailable (%s); using local history", reason)
                    self._api_available = False
                    self._last_api_error = reason
                else:
                    if self._api_available is False:
                        _LOGGER.info("SUEZ API recovered; resuming history synchronization")
                    self._api_available = True
                    self._last_api_error = None
                    self._last_api_fetch = dt_util.utcnow()
                    self._recent_cache_day = today
                    self._recent_cache = recent
                    self._api_ready.set()
                    try:
                        await self._persistent_cache.async_save(today, recent, self._last_api_fetch)
                    except Exception as exc:
                        _LOGGER.warning("SUEZ daily cache save failed: %s", type(exc).__name__)

            # Never promote the open day of an older snapshot into a confirmed
            # historical reading. Missing data stays missing, not zero.
            recent = self._recent_cache or []
            # An index is a dated measurement, separate from a complete daily
            # volume. Keep the latest observed index to avoid a false meter reset.
            valid = [m for m in recent if m.index is not None]
            latest = max(valid, key=lambda m: m.date, default=None)
            if self._recent_cache_day is not None and self._recent_cache_day < today:
                recent = [m for m in recent if m.date < self._recent_cache_day]
            yesterday = confirmed_yesterday(recent, target_day)
            confirmed_recent = without_unindexed_zeros(
                without_provisional_yesterday(recent, target_day)
            )
            diagnostics["api_available"] = self._api_available
            diagnostics["last_api_error"] = self._last_api_error
            diagnostics["last_api_fetch"] = self._last_api_fetch
            diagnostics["last_reading_day"] = latest.date.isoformat() if latest else None
            diagnostics["last_sync"] = self._last_api_fetch.isoformat() if self._last_api_fetch else None
            diagnostics["data_source"] = (
                "offline_cache" if self._api_available is False and recent
                else "offline_recorder" if self._api_available is False
                else "cache" if use_cache else "api"
            )
            can_write = self._api_ready.is_set()

            try:
                last_day = await async_last_history_day(
                    self.hass, str(data[CONF_COUNTER_ID])
                )
                if last_day is None:
                    diagnostics["history_status"] = "api_unavailable" if self._api_available is False else "no_legacy_history"
                else:
                    diagnostics["history_last_day"] = last_day.isoformat()
                    diagnostics["history_pending_days"] = max(
                        0, (today - timedelta(days=2) - last_day).days
                    )
                    if not can_write:
                        diagnostics["history_status"] = (
                            "api_unavailable" if self._api_available is False else "awaiting_api"
                        )
                    else:
                        # Long gaps are recovered by the bounded background worker.
                        # Never block coordinator startup with many API windows.
                        earliest = today - timedelta(days=35)
                        write = self.entry.options.get("history_sync_enabled", True) is True
                        if last_day < earliest - timedelta(days=1):
                            diagnostics["history_status"] = (
                                "backfill_pending" if write else "disabled"
                            )
                            preview = {"new_days": 0}
                        else:
                            async with self.history_lock:
                                preview = await async_continue_history(
                                    self.hass, str(data[CONF_COUNTER_ID]), recent, write=write
                                )
                        diagnostics["history_status"] = (
                            "backfill_pending" if last_day < earliest - timedelta(days=1) and write
                            else "import_requested" if write and preview["new_days"]
                            else "disabled" if not write else "waiting_for_readings" if diagnostics["history_pending_days"] > preview["new_days"] else "up_to_date"
                        )
                        diagnostics["history_pending_days"] = max(
                            0, diagnostics["history_pending_days"] - preview["new_days"]
                        )
                        _LOGGER.info("SUEZ historical continuity result: %s", preview)
            except Exception as exc:
                diagnostics["history_status"] = "error"
                _LOGGER.warning(
                    "SUEZ historical continuity unavailable: %s: %s",
                    type(exc).__name__, exc,
                )
            # Recorder is canonical and fills missing cache days in offline mode.
            # Read the prior year as needed around New Year for 7-day windows,
            # J-2 totals and J-1 charts.
            recorded = []
            years = {today.year, (today - timedelta(days=8)).year}
            for year in sorted(years):
                try:
                    recorded.extend(await async_recorder_daily_readings(
                        self.hass, str(data[CONF_COUNTER_ID]), year
                    ))
                except Exception as exc:
                    _LOGGER.warning("SUEZ Recorder year history unavailable: %s", type(exc).__name__)
            year_measures = merge_year_readings(recorded, daily_readings(confirmed_recent))
            if self._api_available is False and not year_measures and latest is None:
                diagnostics["data_source"] = "offline_no_data"
            # Retain the normal recent-API summary behavior online; offline,
            # include confirmed Recorder days for the same periods.
            summary = consumption_summary(
                year_measures if not can_write else confirmed_recent, today, tariff
            )
            year_summary = consumption_summary(year_measures, today, tariff)
            summary["estimated_year_to_date_cost_eur"] = year_summary["estimated_year_to_date_cost_eur"]
            summary["consumption_year_start"] = year_summary["consumption_year_start"]
            summary["year_to_date_through"] = (
                year_summary["consumption_period_end"]
                if year_summary["estimated_year_to_date_cost_eur"] is not None else None
            )
            summary.update(cost_history(year_measures, today, tariff))
            if not can_write and summary["estimated_year_to_date_cost_eur"] is None:
                # The last complete J-2 prefix is a known historical cost,
                # not an estimate of the missing days. Expose its end date.
                prefix = cost_history(year_measures, today - timedelta(days=1), tariff)["cumulative_cost_history"]
                if prefix:
                    through, amount = prefix[-1]
                    end_day = date.fromisoformat(through)
                    start_day = end_day.replace(month=1, day=1)
                    if any(tariff.price(r.day) > 0 for r in daily_readings(year_measures)
                           if start_day <= r.day <= end_day):
                        summary["estimated_year_to_date_cost_eur"] = amount
                        summary["year_to_date_through"] = through

            # Yesterday's usage and cost must refer to the exact target date.
            # When offline the Recorder can also supply a verified daily state.
            if yesterday is None and not can_write:
                yesterday = next((m for m in year_measures if m.date == target_day), None)
            summary["estimated_yesterday_cost_eur"] = (
                round(yesterday.volume / 1000 * tariff.price(target_day), 2)
                if yesterday is not None and yesterday.volume is not None
                and tariff.price(target_day) > 0 else None
            )
            if can_write:
                try:
                    async_sync_cost_statistics(
                        self.hass, str(data[CONF_COUNTER_ID]),
                        {r.day: r.liters for r in daily_readings(year_measures)},
                        today, tariff,
                    )
                except Exception:
                    _LOGGER.exception("SUEZ cost statistics sync failed")
            _LOGGER.debug("SUEZ year history: %d days read from Recorder", len(recorded))
            # Read-only multi-year summaries, refreshed at most once per day.
            # Do not expose thousands of daily points as sensor attributes.
            try:
                archive_data = await self._archive.load()
                archive_cursor = archive_data["cursor"]
            except Exception as exc:
                archive_data = {"days": {}, "cursor": None}
                archive_cursor = None
                _LOGGER.warning("SUEZ historical archive unavailable: %s: %s", type(exc).__name__, exc)
            annual_price = tariff
            if (self._multi_year_cache_day != today
                    or self._multi_year_archive_cursor != archive_cursor
                    or self._multi_year_price != annual_price):
                try:
                    self._multi_year_cache = await async_recorder_multi_year_summary(
                        self.hass, str(data[CONF_COUNTER_ID]),
                        max(2000, today.year - 5), today.year,
                        annual_price,
                        archive_days=archive_data["days"],
                    )
                    self._multi_year_cache_day = today
                    self._multi_year_archive_cursor = archive_cursor
                    self._multi_year_price = annual_price
                except Exception as exc:
                    _LOGGER.warning(
                        "SUEZ multi-year Recorder summary unavailable: %s: %s",
                        type(exc).__name__, exc,
                    )
            summary["multi_year_summary"] = self._multi_year_cache
            diagnostics["archive_oldest_day"] = min(archive_data["days"], default=None)
            diagnostics["archive_reading_days"] = len(archive_data["days"])
            diagnostics["archive_scan_cursor"] = archive_cursor
            diagnostics["archive_empty_windows"] = archive_data.get("empty_windows", 0)
            now = dt_util.now()
            deadline = next_check(now, self._api_available is not False and yesterday is not None and now.date() == today,
                                  self.entry.options.get("daily_resume_time", DEFAULT_RESUME_TIME))
            self.update_interval = deadline - now.astimezone(deadline.tzinfo)
            diagnostics["next_api_check"] = deadline
            self._ensure_workers()
            return {
                **summary,
                "index": latest.index / 1000 if latest else None,
                "index_date": latest.date.isoformat() if latest else None,
                "yesterday": yesterday.volume if yesterday is not None else None,
                **diagnostics,
            }
        except Exception as exc:
            self.update_interval = timedelta(hours=1)
            raise UpdateFailed(f"SUEZ local refresh failed: {type(exc).__name__}") from exc


async def _async_full_history_after_discovery(hass, entry, lock, api_ready):
    """Only start new Recorder series after bounded discovery completes."""
    from datetime import date
    try:
        await async_discover_older_history(hass, entry, api_ready)
        archive = await HistoricalArchive(
            hass, entry.entry_id, entry.data[CONF_COUNTER_ID]
        ).load()
        today = dt_util.now().date()
        floor = today - timedelta(days=365 * 5)
        cursor = archive.get("cursor")
        exhausted = archive.get("empty_windows", 0) >= 4
        reached_floor = cursor is not None and date.fromisoformat(cursor) <= floor
        if not (exhausted or reached_floor):
            _LOGGER.warning(
                "SUEZ full-history Recorder import postponed: older API scan incomplete"
            )
            return
        await async_sync_full_history(hass, entry, lock, api_ready=api_ready)
    except asyncio.CancelledError:
        raise
    except Exception:
        _LOGGER.exception("SUEZ full-history background worker failed")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = SuezCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator._workers_ready = True
    coordinator._ensure_workers()
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass, entry):
    """Reload only this integration to apply changed options and schedule."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        coordinator = hass.data[DOMAIN][entry.entry_id]
        if coordinator.backfill_task is not None:
            coordinator.backfill_task.cancel()
        if coordinator.older_history_task is not None:
            coordinator.older_history_task.cancel()
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return ok
