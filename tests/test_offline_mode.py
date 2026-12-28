"""Coordinator outage/recovery regression tests with isolated HA and API stubs."""
import asyncio
import copy
from datetime import date, datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "suez_enhanced"
PARIS = ZoneInfo("Europe/Paris")
TODAY = date(2026, 12, 28)
NOW = datetime(2026, 12, 28, 14, 30, tzinfo=PARIS)
FETCHED = datetime(2026, 12, 25, 9, tzinfo=timezone.utc)


class FakeStore:
    data = {}

    def __init__(self, hass, version, key):
        self.key = key

    async def async_load(self):
        return copy.deepcopy(self.data.get(self.key))

    async def async_save(self, payload):
        self.data[self.key] = copy.deepcopy(payload)


class FakeCoordinator:
    def __init__(self, hass, logger, name, update_interval):
        self.hass = hass
        self.update_interval = update_interval

    async def async_config_entry_first_refresh(self):
        self.data = await self._async_update_data()


def module(name, **attrs):
    result = ModuleType(name)
    result.__dict__.update(attrs)
    return result


# Load the actual coordinator and its helpers under an isolated package name.
# The other standalone tests also install HA stubs; do not overwrite theirs.
def load_coordinator():
    stubs = {
        "homeassistant": module("homeassistant", __path__=[]),
        "homeassistant.config_entries": module("homeassistant.config_entries", ConfigEntry=object),
        "homeassistant.core": module("homeassistant.core", HomeAssistant=object),
        "homeassistant.helpers": module("homeassistant.helpers", __path__=[]),
        "homeassistant.helpers.update_coordinator": module(
            "homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=FakeCoordinator, UpdateFailed=RuntimeError,
        ),
        "homeassistant.helpers.storage": module("homeassistant.helpers.storage", Store=FakeStore),
        "homeassistant.util": module("homeassistant.util", __path__=[],
            dt=SimpleNamespace(now=lambda: NOW, utcnow=lambda: NOW.astimezone(timezone.utc))),
        "homeassistant.util.unit_conversion": module(
            "homeassistant.util.unit_conversion", VolumeConverter=SimpleNamespace(UNIT_CLASS="volume")),
        "homeassistant.components": module("homeassistant.components", __path__=[]),
        "homeassistant.components.recorder": module(
            "homeassistant.components.recorder", __path__=[], get_instance=Mock()),
        "homeassistant.components.recorder.models": module(
            "homeassistant.components.recorder.models",
            StatisticData=SimpleNamespace, StatisticMetaData=SimpleNamespace,
            StatisticMeanType=SimpleNamespace(NONE=None)),
        "homeassistant.components.recorder.statistics": module(
            "homeassistant.components.recorder.statistics",
            statistics_during_period=Mock(), get_last_statistics=Mock(),
            async_add_external_statistics=Mock()),
        "homeassistant.const": module("homeassistant.const", UnitOfVolume=SimpleNamespace(LITERS="L")),
        "pysuez": module("pysuez", __path__=[]),
        "pysuez.suez_client": module("pysuez.suez_client",
            SuezClient=Mock(), TelemetryMode=SimpleNamespace(DAILY="daily")),
    }
    spec = spec_from_file_location("offline_test_suez", ROOT / "__init__.py",
                                   submodule_search_locations=[str(ROOT)])
    mod = module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    return mod


integration = load_coordinator()
# These references are retained on the loaded integration module itself.
cache_module = integration.DailyTelemetryCache
fetch_daily = integration.async_fetch_daily


def measure(day, volume, index):
    return SimpleNamespace(date=day, volume=volume, index=index)


def client(response=None, failure=None):
    return SimpleNamespace(
        _connect=AsyncMock(side_effect=failure),
        fetch_telemetry=AsyncMock(return_value=response),
        close_session=AsyncMock(),
    )


def closed_year(end):
    start = end.replace(month=1, day=1)
    return [integration.daily_readings([measure(start + timedelta(days=i), 100, None)])[0]
            for i in range((end - start).days + 1)]


class OfflineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeStore.data.clear()
        integration.dt_util.now = lambda: NOW
        integration.dt_util.utcnow = lambda: NOW.astimezone(timezone.utc)
        self.entry = SimpleNamespace(
            entry_id="test", data={"username": "u", "password": "p", "counter_id": "123"},
            options={"price_per_m3": 8.4}, async_on_unload=Mock(), add_update_listener=Mock(),
        )
        self.hass = SimpleNamespace(
            data={}, config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock()),
            async_create_background_task=Mock(side_effect=self.fake_task),
        )
        self.coordinator = integration.SuezCoordinator(self.hass, self.entry)
        self.recorded = closed_year(date(2026, 12, 24))
        self.rows = [
            measure(date(2026, 12, 24), 100, 100000),
            measure(date(2026, 12, 25), 0, None),
        ]
        self.failed = client(failure=RuntimeError("Token not found in query"))
        self.factory = Mock(return_value=self.failed)
        self.continue_history = AsyncMock(return_value={"new_days": 0})
        self.sync_cost = Mock()
        self.patches = patch.multiple(
            integration, SuezClient=self.factory,
            async_last_history_day=AsyncMock(return_value=date(2026, 12, 24)),
            async_continue_history=self.continue_history,
            async_recorder_daily_readings=AsyncMock(side_effect=lambda h, c, y: [
                row for row in self.recorded if row.day.year == y]),
            async_recorder_multi_year_summary=AsyncMock(return_value={"2026": {"liters": 35800}}),
            async_sync_cost_statistics=self.sync_cost,
        )
        self.patches.start()
        self.addCleanup(self.patches.stop)

    def fake_task(self, coro, name):
        coro.close()
        return SimpleNamespace(done=lambda: False, cancel=Mock())

    async def save_old(self):
        await self.coordinator._persistent_cache.async_save(date(2026, 12, 25), self.rows, FETCHED)

    async def test_offline_startup_loads_platforms_without_cache(self):
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        coordinator = self.hass.data["suez_enhanced"]["test"]
        result = coordinator.data
        self.assertFalse(result["api_available"])
        self.assertEqual(result["last_api_error"], "authentication_token_missing")
        self.assertEqual(result["data_source"], "offline_recorder")
        self.assertIsNone(result["index"])
        self.assertIsNone(result["yesterday"])
        self.assertEqual(result["daily_consumption_history"][-1], ["2026-12-24", 100])
        self.assertEqual(result["year_to_date_through"], "2026-12-24")
        self.assertEqual(result["estimated_year_to_date_cost_eur"], 300.72)
        self.assertEqual(result["next_api_check"], NOW.astimezone(timezone.utc) + timedelta(hours=1))
        self.hass.config_entries.async_forward_entry_setups.assert_awaited_once()
        self.failed.close_session.assert_awaited_once()
        self.continue_history.assert_not_awaited()
        self.sync_cost.assert_not_called()
        self.hass.async_create_background_task.assert_not_called()

    async def test_stale_cache_is_used_not_rewritten_and_recovery_resumes(self):
        await self.save_old()
        before = copy.deepcopy(FakeStore.data)
        self.coordinator._workers_ready = True
        result = await self.coordinator._async_update_data()
        self.assertEqual(result["index"], 100)
        self.assertEqual(result["index_date"], "2026-12-24")
        self.assertIsNone(result["yesterday"])
        self.assertIsNone(result["estimated_yesterday_cost_eur"])
        self.assertEqual(result["last_api_fetch"], FETCHED)
        self.assertEqual(result["history_status"], "api_unavailable")
        self.assertEqual(FakeStore.data, before)
        self.continue_history.assert_not_awaited()
        self.sync_cost.assert_not_called()
        self.hass.async_create_background_task.assert_not_called()
        # Real zero is confirmed by its index; primary polling pauses until tomorrow.
        updated = client(response=[
            measure(date(2026, 12, 25), 120, 100120),
            measure(date(2026, 12, 26), 130, 100250),
            measure(date(2026, 12, 27), 0, 100250),
            measure(TODAY, 0, None),
        ])
        self.factory.return_value = updated
        result = await self.coordinator._async_update_data()
        self.assertTrue(result["api_available"])
        self.assertIsNone(result["last_api_error"])
        self.assertEqual(result["yesterday"], 0)
        self.assertEqual(result["estimated_yesterday_cost_eur"], 0)
        self.assertEqual(result["index"], 100.25)
        self.assertEqual(result["daily_consumption_history"][-1], ["2026-12-27", 0])
        self.assertEqual(result["next_api_check"], datetime(2026, 12, 29, 5, tzinfo=timezone.utc))
        self.continue_history.assert_awaited_once()
        self.sync_cost.assert_called_once()
        self.hass.async_create_background_task.assert_called_once()
        self.assertNotEqual(FakeStore.data, before)
        updated.close_session.assert_awaited_once()
        count = self.factory.call_count
        await self.coordinator._async_update_data()
        self.assertEqual(self.factory.call_count, count)

    async def test_old_schema_cache_and_open_day_are_not_promoted(self):
        await self.coordinator._persistent_cache.async_save(
            date(2026, 12, 27), [
                measure(date(2026, 12, 26), 100, 100000),
                measure(date(2026, 12, 27), 20, 100020),
            ])
        result = await self.coordinator._async_update_data()
        self.assertIsNone(result["last_api_fetch"])
        self.assertIsNone(result["yesterday"])
        self.assertEqual(result["index_date"], "2026-12-27")
        self.assertEqual(result["index"], 100.02)
        self.assertNotIn(["2026-12-27", 20], result["daily_consumption_history"])

    async def test_invalid_api_response_preserves_good_cache(self):
        await self.save_old()
        before = copy.deepcopy(FakeStore.data)
        self.factory.return_value = client(response=[measure(TODAY, 0, None)])
        result = await self.coordinator._async_update_data()
        self.assertFalse(result["api_available"])
        self.assertEqual(result["last_api_error"], "invalid_telemetry")
        self.assertEqual(result["index"], 100)
        self.assertEqual(FakeStore.data, before)

    async def test_same_day_confirmed_cache_avoids_api_and_reports_unknown_connectivity(self):
        await self.coordinator._persistent_cache.async_save(TODAY, [
            measure(date(2026, 12, 27), 123, 123000),
        ], NOW.astimezone(timezone.utc))
        result = await self.coordinator._async_update_data()
        self.assertIsNone(result["api_available"])
        self.assertEqual(result["yesterday"], 123)
        self.assertEqual(result["data_source"], "cache")
        self.factory.assert_not_called()
        self.continue_history.assert_not_awaited()
        self.sync_cost.assert_not_called()

    async def test_offline_yesterday_can_be_recovered_from_recorder(self):
        self.recorded = closed_year(date(2026, 12, 27))
        result = await self.coordinator._async_update_data()
        self.assertFalse(result["api_available"])
        self.assertEqual(result["yesterday"], 100)
        self.assertEqual(result["estimated_yesterday_cost_eur"], 0.84)
        self.assertEqual(result["next_api_check"], NOW.astimezone(timezone.utc) + timedelta(hours=1))

    async def test_cache_for_other_counter_or_future_date_rejected(self):
        await self.save_old()
        key = "suez_enhanced_daily_test"
        FakeStore.data[key]["counter_id"] = "999"
        self.assertIsNone(await self.coordinator._persistent_cache.async_load_latest(TODAY))
        FakeStore.data[key]["counter_id"] = "123"
        FakeStore.data[key]["day"] = "2026-12-29"
        self.assertIsNone(await self.coordinator._persistent_cache.async_load_latest(TODAY))

    async def test_no_local_data_still_returns_available_diagnostics(self):
        self.recorded = []
        result = await self.coordinator._async_update_data()
        self.assertFalse(result["api_available"])
        self.assertIsNone(result["index"])
        self.assertIsNone(result["estimated_year_to_date_cost_eur"])
        self.assertEqual(result["daily_consumption_history"], [])
        self.assertEqual(result["data_source"], "offline_no_data")

    async def test_forward_worker_waits_while_api_is_offline(self):
        worker = integration.async_forward_backfill
        gate = asyncio.Event()
        last_day = AsyncMock(return_value=TODAY - timedelta(days=2))
        factory = Mock()
        fake_asyncio = SimpleNamespace(sleep=AsyncMock(), CancelledError=asyncio.CancelledError)
        with patch.dict(worker.__globals__, {
                "asyncio": fake_asyncio, "async_last_history_day": last_day,
                "SuezClient": factory, "dt_util": integration.dt_util}):
            task = asyncio.create_task(worker(self.hass, self.entry, asyncio.Lock(), gate))
            try:
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                last_day.assert_not_awaited()
                factory.assert_not_called()
                gate.set()
                await asyncio.wait_for(task, timeout=1)
                last_day.assert_awaited_once()
                factory.assert_not_called()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)


class ApiCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_connection_closes_session(self):
        failed = client(failure=RuntimeError("Token not found in query"))
        with self.assertRaises(RuntimeError):
            await fetch_daily(failed, TODAY, TODAY)
        failed.close_session.assert_awaited_once()
        failed.fetch_telemetry.assert_not_awaited()

    async def test_failed_fetch_preserves_original_error_even_if_close_fails(self):
        failed = client()
        failed.fetch_telemetry.side_effect = ValueError("bad response")
        failed.close_session.side_effect = RuntimeError("close failed")
        with self.assertRaisesRegex(ValueError, "bad response"):
            await fetch_daily(failed, TODAY, TODAY)
        failed.close_session.assert_awaited_once()

    async def test_cancelled_fetch_closes_session(self):
        started = asyncio.Event()
        async def pending():
            started.set()
            await asyncio.Event().wait()
        pending_client = client()
        pending_client._connect.side_effect = pending
        task = asyncio.create_task(fetch_daily(pending_client, TODAY, TODAY))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        pending_client.close_session.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
