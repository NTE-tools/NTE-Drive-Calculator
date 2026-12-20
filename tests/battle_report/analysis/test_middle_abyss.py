# 校验三场范围和旧双场战报互不串场，迁移保留既有页面状态。
from pathlib import Path
import sqlite3
import unittest

from src.services.battle_report.history.projection import analysis_scope_range, character_analysis_scopes


class MiddleAbyssTests(unittest.TestCase):
    def test_scope_and_unique_role(self):
        evidence = {"hits": [
            {"relative_time_us": i * 10, "character_id": role, "abyss_half": half}
            for i, (role, half) in enumerate([(1, "upper"), (2, "middle"), (1, "lower")])
        ]}
        self.assertEqual(character_analysis_scopes(evidence), {1: None, 2: "middle"})
        self.assertEqual(analysis_scope_range(evidence, {}, "middle"), (10, 20))
        self.assertEqual(analysis_scope_range(evidence, {"abyss": {"active_half": "Middle Line"}}, "current"), (10, 20))
        evidence["hits"].pop(1)
        self.assertIsNone(analysis_scope_range(evidence, {}, "middle"))
        self.assertEqual(analysis_scope_range(evidence, {}, "first"), (0, 20))

    def test_page_selection_migration(self):
        folder = Path(__file__).resolve().parents[3] / "src/storage/sqlite/schema"
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("CREATE TABLE battle_record (battle_record_id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO battle_record VALUES (9)")
        sql = (folder / "014_user_data_v13.sql").read_text("utf-8")
        db.executescript(sql[sql.index("CREATE TABLE battle_report_page_state"):].split(";")[0] + ";")
        old = (folder / "026_user_data_v25.sql").read_text("utf-8")
        for statement in old.split(";"):
            if "ALTER TABLE battle_report_page_state" in statement:
                db.execute(statement[statement.index("ALTER TABLE battle_report_page_state"):])
        db.execute("INSERT INTO battle_report_page_state VALUES(1,9,'second','time',3,9,11)")
        db.executescript((folder / "055_user_data_v54.sql").read_text("utf-8"))
        self.assertEqual(db.execute("SELECT * FROM battle_report_page_state").fetchone(),
                         (1, 9, "second", "time", 3, 9, 11))
        db.execute("UPDATE battle_report_page_state SET last_detail_scope='middle'")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE battle_report_page_state SET last_detail_scope='unknown'")
        db.execute("DELETE FROM battle_record")
        self.assertIsNone(db.execute("SELECT last_battle_record_id FROM battle_report_page_state").fetchone()[0])
