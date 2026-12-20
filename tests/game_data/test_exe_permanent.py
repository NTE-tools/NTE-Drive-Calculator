# 核对虚线彼方精炼曲线的属性、计算类及条件边界。
from unittest import TestCase

from src.domain.equipment.properties.fork_permanent_property import (
    resolve_fork_permanent_properties,
)
from src.storage.sqlite.catalog.fork_permanent_projection import (
    FORK_PERMANENT_EVIDENCE_SQL, cursor_dicts,
)


class ExePermanentTest(TestCase):
    def test_complete_curve_and_rejected_evidence(self):
        import sqlite3
        from pathlib import Path
        from contextlib import closing

        path = Path(__file__).resolve().parents[2] / "data/game_static.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            rows = [row for row in cursor_dicts(conn.execute(FORK_PERMANENT_EVIDENCE_SQL))
                    if row["fork_id"] == "fork_exe"]

        def resolve(data):
            return resolve_fork_permanent_properties(data, {"fork_exe": range(1, 6)})[0]

        values = resolve(rows)
        self.assertEqual(len(values), 10)
        for prop, curve in [
            ("CritDamageBase", [28, 31, 34, 37, 40]),
            ("AtkUp", [28, 35, 42, 49, 56]),
        ]:
            self.assertEqual([(v.refinement_level, round(v.property_value * 100, 5))
                              for v in values if v.property_id == prop],
                             list(enumerate(curve, 1)))
        for mutation in [
            {"calculation_asset_path": "wrong"}, {"source_require_tags_json": '["dark"]'},
            {"parameter_ordinal": 2}, {"modifier_operation": "wrong"},
        ]:
            with self.subTest(mutation=mutation):
                self.assertFalse(resolve([
                    {**r, **mutation} if r["star_level"] == 2 and r["property_id"] == "AtkUp"
                    else r for r in rows
                ]))
        self.assertFalse(resolve([r for r in rows if r["star_level"] != 5]))
        self.assertFalse(resolve(rows + [dict(r, value=123) for r in rows]))
