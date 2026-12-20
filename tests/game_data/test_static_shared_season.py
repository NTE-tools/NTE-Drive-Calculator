# 赛季可共享同一 Buff；升级保留历史组件，未知配置不得继承已审计条件。
import sqlite3
from types import SimpleNamespace

import pytest

from tools.game_data.static_database_build_support import SCHEMA_PATHS, StaticDatabaseError
from tools.game_data.static_database_encounter_imports import EncounterImportMixin


@pytest.fixture
def previous():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE source_row(source_row_id INTEGER PRIMARY KEY);
        INSERT INTO source_row VALUES(1),(2);
        CREATE TABLE outer_realm_rotation(level_config_id TEXT PRIMARY KEY,inference_ordinal INTEGER);
        INSERT INTO outer_realm_rotation VALUES('Abyss_17',0),('Abyss_18',1);
    """)
    for path in SCHEMA_PATHS:
        if path.name.startswith(("022_", "026_", "037_", "040_")):
            db.executescript(path.read_text(encoding="utf8"))
    try:
        yield db
    finally:
        db.close()


def migration():
    return next(p for p in SCHEMA_PATHS if p.name.startswith("046_")).read_text(encoding="utf8")


def test_upgrade_preserves_children_rollback_retry(previous):
    db = previous
    db.executescript("""
        INSERT INTO outer_realm_season_buff VALUES ('Abyss_17','A','same','X','Y','asset',1,1,2);
        INSERT INTO outer_realm_season_buff_component VALUES
            ('Abyss_17',0,'whole_battle','AtkUp',0.1,NULL,NULL,1,'curve',2,'asset');
    """)
    second = "INSERT INTO outer_realm_season_buff VALUES ('Abyss_18','B','same','X','Y','asset',1,2,2)"
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(second)
    db.rollback()
    children = "SELECT * FROM outer_realm_season_buff_component"
    original = db.execute(children).fetchall()
    # 在恢复子项时模拟故障，撤销整轮操作后仍能重试。
    db.executescript("""
        CREATE TRIGGER reject_restore BEFORE INSERT ON outer_realm_season_buff_component
        BEGIN SELECT RAISE(ABORT,'trial'); END;
    """)
    with pytest.raises(sqlite3.IntegrityError, match="trial"):
        db.executescript(migration())
    db.rollback()
    assert db.execute(children).fetchall() == original
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(second)
    db.rollback()
    db.execute("DROP TRIGGER reject_restore")
    db.executescript(migration())
    db.execute(second)
    assert db.execute(children).fetchall() == original
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(second)
    db.execute("DELETE FROM outer_realm_season_buff WHERE level_config_id='Abyss_18'")
    assert db.execute(children).fetchall() == original
    assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_audited_shared_buff_and_rejected_changed_path(previous):
    db = previous
    db.executescript(migration())
    # 即使只查询历史赛季，已核实的共享定义也应保留。
    db.execute("UPDATE outer_realm_rotation SET inference_ordinal=NULL")
    db.commit()
    entry = {"bAddToCharacter": True, "BuffGE": {"AssetPathName": "/Game/unknown"}}
    rows = {
        "abyss_buff_curves": {
            f"Buff_Abyss_Phase_017_{name}Pen": {"Keys": [{"Value": .25}]}
            for name in ("Chaos", "Cosmos", "Incantation", "Lakshana", "Nature", "Psyche", "Psychically")
        },
        "abyss_seasons": {
            key: {"BuffID": "abyss_17_buff_01", "SeasonName": {"LocalizedString": key}}
            for key in ("Abyss_17", "Abyss_18")
        },
        "abyss_buff_configs": {"abyss_17_buff_01": {
            "BuffName": {"LocalizedString": "万籁终焉"}, "BuffDesc": {"LocalizedString": "描述"},
            "CloneBuffArray": [entry],
        }},
    }
    builder = SimpleNamespace(connection=db, rows=rows, source_row_id=lambda _, k: 2 if k == "Abyss_18" else 1)
    with pytest.raises(StaticDatabaseError, match="Abyss_18"):
        with db:
            EncounterImportMixin._import_outer_realm_buffs(builder)
    assert not db.execute("SELECT * FROM outer_realm_season_buff").fetchall()
    entry["BuffGE"]["AssetPathName"] = (
        "/Game/Blueprints/Abilities/Buff/Abyss/Phases/P17/Buff_Abyss_Phase_017.Buff_Abyss_Phase_017_C"
    )
    EncounterImportMixin._import_outer_realm_buffs(builder)
    assert db.execute("SELECT season_source_row_id,buff_source_row_id FROM outer_realm_season_buff "
                      "ORDER BY level_config_id").fetchall() == [(1, 1), (2, 1)]
    assert db.execute("SELECT level_config_id,count(*) FROM outer_realm_season_buff_component "
                      "GROUP BY level_config_id").fetchall() == [("Abyss_17", 7), ("Abyss_18", 7)]
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
