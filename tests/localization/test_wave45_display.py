# 战报热切换保留环境预设、原始事实、筛选输入、逐击 ID 与数值。
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QWidget

from src.domain.battle_report.analysis.composition import BattleRangeSkillSummary
from src.domain.battle_report.timeline.events import BattleAnalysisHit
from src.features.battle_report.analysis.target_conditions import BattleTargetConditionSelector
from src.features.battle_report.analysis.view import BattleLongAnalysisView
from src.integrations.preferences.game_text import game_value
from src.integrations.preferences.locale_files import LocaleFiles
from src.ui.common.display_projection import set_display_catalog
from src.ui.common.live_language import LiveCatalog, refresh_language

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


def monster(locale):
    return game_value(locale, "monster_catalog", ["Boss_07_BP"], "name_zh", "塞润尼缇")


def test_preset_identity(screen):
    window, live, switch = screen
    selector = BattleTargetConditionSelector(window, text_catalog=live)
    data = {"open_world": [{"target_id": "Boss_07_BP", "name_zh": "塞润尼缇",
                            "monster_level": 90, "profile": {}}]}
    original = deepcopy(data)
    selector.set_catalog(data)
    item = selector.open_world_list.item(0)
    item.setCheckState(Qt.Checked)
    preset = selector.current_preset()
    assert preset["primary_target_id"] == "Boss_07_BP"
    signals = []
    selector.preset_changed.connect(signals.append)
    for locale in CYCLE:
        switch(locale)
        assert selector.current_preset() == preset and data == original
        assert item.checkState() == Qt.Checked and not signals
        assert item.text() == selector.open_world_primary.currentText() == monster(locale)
        assert item.data(Qt.UserRole) == original["open_world"][0]


def test_hit_identity_and_search(screen):
    window, live, switch = screen
    view = BattleLongAnalysisView(window, text_catalog=live)
    hit = BattleAnalysisHit("hit-one", 1, 0, 1003, "早雾", "正心", "正心", "", "", "",
                            "Boss_07_BP", "塞润尼缇", 125, "outgoing", False, "direct",
                            ability_id="GA_Adler_Passive_2")
    original = deepcopy(hit)
    row = BattleRangeSkillSummary(hit.character_id, hit.character_name, hit.skill_name, hit.damage_name,
                                  hit.classification, 1, hit.damage, 100.0, hit.ability_id)
    view._analysis = SimpleNamespace(hits=(hit,), skills=(row,), hit_replays=())
    view._render_skills()
    view._render_log()
    view.log_filter.setText("早雾")
    for locale in CYCLE:
        switch(locale)
        role = game_value(locale, "character", [1003], "name_zh", "早雾")
        skill = game_value(locale, "gameplay_ability_catalog", [hit.ability_id], "name_zh", "正心")
        assert view.log_filter.text() == "早雾"
        assert view.log_table.item(0, 2).text() == view.skills_table.item(0, 0).text() == role
        assert view.skills_table.item(0, 2).text() == skill
        assert view.log_table.item(0, 5).text() == monster(locale)
        assert view.log_table.item(0, 6).text() == "125"
        assert view.log_table.item(0, 9).data(Qt.UserRole) == "hit-one"
        for query in (role, skill, monster(locale), "早雾"):
            view.log_filter.setText(query)
            assert view._filtered_hits() == (original,)
        assert hit == original
