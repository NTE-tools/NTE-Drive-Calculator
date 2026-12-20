-- 静态库 v46：赛季配置为身份，不同赛季可引用同一原始 Buff。
SAVEPOINT shared_season_buff;
-- 外键保持开启。先暂存子项再重建父表，避免 DROP 隐式级联丢失历史组件。
CREATE TEMP TABLE saved_season_components_v46 AS
    SELECT * FROM outer_realm_season_buff_component;
DELETE FROM outer_realm_season_buff_component;
CREATE TABLE outer_realm_season_buff_v46 (
    level_config_id TEXT PRIMARY KEY NOT NULL REFERENCES outer_realm_rotation(level_config_id),
    season_name_zh TEXT NOT NULL,
    buff_id TEXT NOT NULL,
    buff_name_zh TEXT NOT NULL,
    description_zh TEXT NOT NULL,
    gameplay_effect_path TEXT NOT NULL,
    add_to_character INTEGER NOT NULL CHECK (add_to_character IN (0, 1)),
    season_source_row_id INTEGER NOT NULL REFERENCES source_row(source_row_id),
    buff_source_row_id INTEGER NOT NULL REFERENCES source_row(source_row_id)
);
INSERT INTO outer_realm_season_buff_v46 SELECT * FROM outer_realm_season_buff;
DROP TABLE outer_realm_season_buff;
ALTER TABLE outer_realm_season_buff_v46 RENAME TO outer_realm_season_buff;
CREATE INDEX idx_outer_realm_season_buff_id ON outer_realm_season_buff(buff_id);
INSERT INTO outer_realm_season_buff_component SELECT * FROM saved_season_components_v46;
DROP TABLE temp.saved_season_components_v46;
RELEASE shared_season_buff;
