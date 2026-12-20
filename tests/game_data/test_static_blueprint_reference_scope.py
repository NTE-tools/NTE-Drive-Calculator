# 验证包内导出元数据去重不丢弃技能、继承与跨包依赖。
import sqlite3
import unittest

from tools.game_data.static_database_blueprint_imports import (
    _character_maps, _local_export_metadata_reference, StaticDatabaseError,
)


class BlueprintReferenceScopeTests(unittest.TestCase):
    def test_actor_key_ignores_case_but_rejects_ambiguous_packages(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE character(character_id INTEGER, actor_path TEXT)")
        db.execute("INSERT INTO character VALUES(1019, '/Game/Player_019_Mint.Mint_C')")
        actors, _ = _character_maps(db)
        self.assertEqual(1019, actors["/game/player_019_mint"])
        self.assertNotIn("/game/player_019_mint_extra", actors)
        db.execute("INSERT INTO character VALUES(1039, '/game/player_019_mint')")
        with self.assertRaises(StaticDatabaseError):
            _character_maps(db)

    def test_only_local_export_metadata_is_omitted(self):
        for field in ("Outer", "ClassDefaultObject", "Children[2]", "FuncMap.Calculate"):
            self.assertTrue(_local_export_metadata_reference(f"$[1].{field}", "/Game/A", "/game/a"))
            self.assertFalse(_local_export_metadata_reference(f"$[1].{field}", "/Game/A", "/Game/B"))
        for field in ("Super", "Template", "Properties.FollowSkillClass", "Properties.Outer"):
            self.assertFalse(_local_export_metadata_reference(f"$[1].{field}", "/Game/A", "/Game/A"))
