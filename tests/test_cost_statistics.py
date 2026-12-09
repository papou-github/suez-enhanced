"""Cost import accounting, gaps, tariffs and calendar regression tests."""
import ast
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1] / 'custom_components' / 'suez_enhanced'
tree = ast.parse((ROOT / 'cost_statistics.py').read_text())
fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'build_cost_statistics')
ns = dict(date=date, timedelta=timedelta, isfinite=isfinite,
          StatisticData=lambda **kw: SimpleNamespace(**kw),
          local_midnight_utc=lambda d: datetime.combine(d + timedelta(days=1), datetime.min.time(), ZoneInfo('Europe/Paris')).astimezone(timezone.utc))
exec(compile(ast.Module(body=[fn], type_ignores=[]), '<cost>', 'exec'), ns)
build = ns['build_cost_statistics']

class CostStatisticsTests(unittest.TestCase):
    def test_baseline_and_tariff_change(self):
        tariff = SimpleNamespace(price=lambda d: 8 if d.day == 1 else 10)
        rows = build({date(2026,1,1):100, date(2026,1,2):200}, 2026, date(2026,1,2), tariff)
        self.assertEqual([r.sum for r in rows], [0, .8, 2.8])
        self.assertEqual(rows[-1].sum - rows[0].sum, 2.8)
    def test_missing_january_first(self):
        self.assertEqual(build({date(2026,1,2):100},2026,date(2026,1,5),SimpleNamespace(price=lambda d:8)), [])
    def test_gap_and_cutoff(self):
        t=SimpleNamespace(price=lambda d:8)
        readings={date(2026,1,1):100, date(2026,1,3):500}
        self.assertEqual(len(build(readings,2026,date(2026,1,5),t)),2)
        self.assertEqual(build(readings,2026,date(2025,12,31),t),[])
    def test_invalid_volume(self):
        with self.assertRaises(ValueError):
            build({date(2026,1,1):float('nan')},2026,date(2026,1,2),SimpleNamespace(price=lambda d:8))
    def test_dst_and_rebuild(self):
        t=SimpleNamespace(price=lambda d:8)
        start=date(2026,1,1)
        readings={start+timedelta(days=i):100 for i in range(365)}
        rows=build(readings,2026,date(2026,12,31),t)
        self.assertEqual(len(rows),366)
        self.assertAlmostEqual(rows[-1].sum,292)
        self.assertEqual(len({r.start for r in rows}),366)
        self.assertEqual([r.sum for r in rows],[r.sum for r in build(readings,2026,date(2026,12,31),t)])
