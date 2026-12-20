-- 仅扩展页面选区。原始战报、历史时间范围与角色选择不变。
CREATE TABLE battle_report_page_state_v54 (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    last_battle_record_id INTEGER REFERENCES battle_record(battle_record_id) ON DELETE SET NULL,
    last_detail_scope TEXT NOT NULL DEFAULT 'current'
        CHECK (last_detail_scope IN ('current', 'first', 'middle', 'second')),
    updated_at_utc TEXT NOT NULL,
    analysis_start_us INTEGER CHECK (analysis_start_us IS NULL OR analysis_start_us >= 0),
    analysis_end_us INTEGER CHECK (analysis_end_us IS NULL OR analysis_end_us >= 0),
    analysis_character_id INTEGER CHECK (analysis_character_id IS NULL OR analysis_character_id > 0)
);
INSERT INTO battle_report_page_state_v54
    SELECT singleton_id, last_battle_record_id, last_detail_scope, updated_at_utc,
           analysis_start_us, analysis_end_us, analysis_character_id
    FROM battle_report_page_state;
DROP TABLE battle_report_page_state;
ALTER TABLE battle_report_page_state_v54 RENAME TO battle_report_page_state;
