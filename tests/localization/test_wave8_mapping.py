# 校验跨表迁移、推荐说明和韩语同名怪物不污染原始身份。
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from src.features.battle_report.analysis.target_conditions import BattleTargetConditionSelector
from src.features.static_catalog.display_text import catalog_caption
from src.integrations.preferences.game_text import catalog_field, game_value
from src.integrations.preferences.locale_files import LocaleFiles
from src.ui.common.display_projection import set_display_catalog
from src.ui.common.game_text import game_text
from src.ui.common.live_language import LiveCatalog, refresh_language
from tools.i18n.game_text import recommendation_desc, resolve

NTE_TEST_TIER = "core"
CYCLE = ("en-US", "ko-KR", "zh-Hant", "zh-CN")


@pytest.fixture
def screen(tmp_path):
    app = QApplication.instance() or QApplication([])
    files = LocaleFiles(Path(__file__).resolve().parents[2]/"assets/locales", tmp_path/"patches")
    window = QWidget()
    window.text_catalog = LiveCatalog(files.base)
    window._language_excluded = frozenset()
    window._nav_buttons = {}
    set_display_catalog(files.base)
    try:
        yield window, window.text_catalog, lambda locale: refresh_language(window, files.load(locale))
    finally:
        set_display_catalog(None)
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()


def test_only_verified_move():
    key = "diyBoss_goal_txt"
    identity = ("feast_stage", "DiyBossStage1", "mechanism_category_title")
    item = dict(source="额外挑战目标", table="/Game/Text/UI/ST_UI_wzj.ST_UI_wzj", key=key, method="source")
    langs = {"zh-CN": {"NewStringTable": {key: item["source"]}}}
    index = {key: ["NewStringTable"]}
    assert resolve(item.copy(), index, langs, identity=identity) == ("NewStringTable", "ok")
    assert resolve(item.copy(), index, langs, identity=("other", *identity[1:]))[1] == "namespace"
    assert resolve(dict(item, source="changed"), index, langs, identity=identity)[1] == "namespace"
    assert resolve(dict(item, method="conflict"), index, langs, identity=identity)[1] == "conflicting_sources"
    langs["zh-CN"]["ST_UI_wzj"] = {key: "changed"}
    index[key].append("ST_UI_wzj")
    assert resolve(item, index, langs, identity=identity)[1] == "source_changed"


def test_recommendation_identity_and_boss_alias():
    data = {"RecommendForkList": [{"ForkItemId": "a", "Desc": {"Key": "Cultivation_83"}}]}
    row = dict(ordinal=0, fork_id="a")
    assert recommendation_desc(data, row) == {"Key": "Cultivation_83"}
    assert recommendation_desc(data, dict(row, fork_id="b")) is None
    assert recommendation_desc(data, dict(row, ordinal=-1)) is None
    assert recommendation_desc(data, dict(row, ordinal=1)) is None
    item = dict(method="unbound", table=None, key=None, source="玛门")
    identity = ("feast_stage_difficulty", "DiyBossStage8", "1", "monster_static_big_world",
                "boss_17_BP_DiyBoss", "boss_name_zh")
    index = {"boss_17_Name": ["ST_ActorName"]}
    langs = {"zh-CN": {"ST_ActorName": {"boss_17_Name": "玛门"}}}
    assert resolve(item.copy(), index, langs, identity=identity)[1] == "ok"
    assert resolve(item.copy(), index, langs, identity=(*identity[:-2], "different", identity[-1]))[1] == "no_binding"


def test_distinct_monster_sources_and_switch(screen):
    window, live, switch = screen
    raw = "墨菲克斯"
    monster = QLabel(window)
    monster.setText(catalog_caption(live, raw, formal_id="boss_05_BP"))
    clone = QLabel(window)
    clone.setText(catalog_caption(live, raw, formal_id="WeeklyClone_Boss05"))
    pool = QLabel(window)
    pool.setText(game_text(live, "abyss_monster_pool_entry", ("Abyss_10_12_1_1", 0), raw, "monster_name_zh"))
    note = QLabel(window)
    note.setText(game_text(live, "character_cultivation_fork_recommendation", (1003, 0), "系统推荐", "description_zh"))
    selector = BattleTargetConditionSelector(window, text_catalog=live)
    selector.set_catalog({"open_world": [{"name_zh": raw, "target_id": "boss_05_BP",
                                          "monster_level": 90, "profile": {}}]})
    selector.open_world_list.item(0).setCheckState(Qt.Checked)
    initial = selector.current_preset()
    signals = []
    selector.preset_changed.connect(signals.append)
    assert catalog_field("ko-KR", "scene", raw) is None
    for locale, expected, recommendation in zip(CYCLE, ("Morphix", "모픽스", raw, raw),
                                                ("Recommended", "시스템 추천", "系統推薦", "系统推荐")):
        switch(locale)
        assert monster.text() == clone.text() == selector.open_world_primary.currentText() == expected
        assert pool.text() == ("모픽스…" if locale == "ko-KR" else expected)
        assert note.text() == recommendation
        assert selector.current_preset() == initial and not signals
        assert game_value(locale, "monster_catalog", ("boss_05_BP",), "name_zh", "custom") == "custom"
