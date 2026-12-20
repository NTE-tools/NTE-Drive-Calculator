# 验证多语言只刷新显示；保留原始词条、表格数值、用户草稿、队伍和匹配身份。
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QWidget, QTableWidget, QTableWidgetItem

from src.domain.teams.models import TeamRole
from src.features.blueprints.page import BlueprintPage
from src.features.configuration.editing.form import _display_role
from src.features.identification.controller import IdentificationController
from src.features.teams.cards import role_button
from src.integrations.preferences.locale_files import LocaleFiles
from src.ui.common.display_projection import set_display_catalog
from src.ui.common.game_display import add_choices, display_cell, joined
from src.ui.common.gear_text import gear_text
from src.ui.common.live_language import LiveCatalog, refresh_language
from src.ui.common.text_catalog import plain_label
from src.ui.common.widgets import SearchableComboBox
from src.ui.role_suit_matching.dialog import MatchingEditorDialog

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


def test_editable_combo_and_score_sheet(screen):
    window, live, switch = screen
    values = ["暴击率%", "暴击伤害%"]
    combo, draft = SearchableComboBox(window), SearchableComboBox(window)
    events = []
    for widget in (combo, draft):
        add_choices(widget, live, values, "equipment_attribute")
        widget.setCurrentIndex(1)
        widget.refresh_search_items()
    draft.setEditText("未输入完")
    draft.lineEdit().setCursorPosition(2)
    for widget in (combo, draft):
        widget.currentTextChanged.connect(events.append)
        widget.currentIndexChanged.connect(events.append)
        widget.lineEdit().textChanged.connect(events.append)
    table = QTableWidget(1, 2, window)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    display_cell(table, 0, 0, gear_text(live, values[1]))
    table.setItem(0, 1, QTableWidgetItem("1.250"))
    table.itemChanged.connect(events.append)
    table.setCurrentCell(0, 1)
    summary = plain_label(joined(" > ", (gear_text(live, s) for s in values)), window)
    for locale in CYCLE:
        switch(locale)
        assert combo.currentData() == values[1]
        assert combo.currentText() == table.item(0, 0).text() == gear_text(live, values[1])
        assert combo.currentText() in summary.text()
        if locale == "en-US":
            assert summary.text() == "CRIT Rate% > CRIT DMG%"
        assert draft.currentText() == "未输入完" and draft.lineEdit().cursorPosition() == 2
        assert table.item(0, 1).text() == "1.250" and table.currentColumn() == 1
        assert not events
        assert IdentificationController._combo_data_or_resolved_text(None, combo, values) == values[1]
    draft.setEditText("")
    assert not IdentificationController._combo_data_or_resolved_text(None, draft, values)
    table.setItem(0, 0, QTableWidgetItem("custom"))
    switch("en-US")
    assert table.item(0, 0).text() == "custom"


def test_role_team_blueprint_and_matching_editor(screen):
    window, live, switch = screen
    team = role_button(TeamRole(1003, "早雾"), parent=window, checkable=True, catalog=live)
    team.setChecked(True)
    custom = role_button(TeamRole(99999, "早雾", custom=True), parent=window, catalog=live)
    data = dict(name_zh="早雾", character_id=1003)
    tab = plain_label(_display_role(live, data), window)
    suit = "「真红：双生蝶」"
    board = BlueprintPage._build_role_group(SimpleNamespace(text_catalog=live), "早雾",
                                            dict(blueprints=[], suit_name=suit), show_all=True)
    board.setParent(window)
    dialog = MatchingEditorDialog(live, window, embedded=True)
    dialog.load(([(1003, "早雾", "S")], [("S", suit)], {}, {"extra_suits": {}}, {}))
    frozen = deepcopy(dialog.draft)
    entry = dialog.role_list.item(0)
    prior = entry.data(Qt.UserRole)
    changes = []
    dialog.role_list.itemChanged.connect(changes.append)
    for locale in CYCLE:
        switch(locale)
        assert team.text() == tab.text() and team.text() in board.title()
        assert team.text() in entry.text() and team.text() in team.toolTip()
        assert custom.text() == "早雾" and team.isChecked()
        assert dialog.draft == frozen and entry.data(Qt.UserRole) == prior and not changes
        if locale == "en-US":
            assert "早雾" not in board.title() and suit not in board.title()
        if locale == "zh-CN":
            assert "早雾" in entry.text() and suit in entry.text()
    switch("en-US")
    dialog.search.setText(team.text())
    assert dialog.role_list.count() == 1 and dialog.role_list.item(0).data(Qt.UserRole) == prior


def test_weight_edit_uses_property_id_even_if_visible_names_collide(screen, monkeypatch):
    from PySide6.QtWidgets import QComboBox, QInputDialog
    from src.features.configuration.editing import form

    window, live, switch = screen
    switch("en-US")
    window._config_weight_sub_choices = [("暴击率", "first"), ("暴击率", "second")]
    window._config_dirty_character_ids = set()
    data = {"source": {"character_id": 1003, "weights": {}}}
    staged = []

    def select_second(dialog):
        box = dialog.findChild(QComboBox)
        assert box.itemText(0) == box.itemText(1) == "CRIT Rate"
        box.setCurrentIndex(1)
        return 1

    monkeypatch.setattr(QInputDialog, "exec", select_second)
    monkeypatch.setattr(form, "_stage_weight_draft", lambda _, draft: staged.append(deepcopy(draft)))
    form.add_weight(window, "source", data, lambda: None, text_catalog=live)
    assert data["source"]["weights"] == {"second": 0.5}
    switch("ko-KR")
    assert staged == [data] and window._config_dirty_character_ids == {1003}


def test_awakening_and_stat_caption_refresh_do_not_change_profile(screen):
    from src.features.allocation.results.results_bonus_view import _display_bonus_stat_label
    from src.features.official_role.role_awakening import _build_awakening_group

    window, live, switch = screen
    editor = {}
    detail = {"profile": {"awakening_level": 1, "selected_awaken_effect_ids": ["Effect1"]},
              "awakenings": [dict(effect_id="Effect1", awaken_type="Awaken_Effect",
                                  title_zh="弥散性的朦白", description_zh="custom")]}
    original = deepcopy(detail)
    group = _build_awakening_group(window, 1003, detail, editor)
    group.setParent(window)
    check = editor["awakening_checks"]["Effect1"]
    level = editor["awakening_level"]
    stat = plain_label(_display_bonus_stat_label("暗属性异能伤害增强", text_catalog=live), window)
    events = []
    check.toggled.connect(events.append)
    level.valueChanged.connect(events.append)
    for locale in CYCLE:
        switch(locale)
        assert level.prefix() == live.render("ui.official_role.build_awakening_group.awakening_level")
        assert check.isChecked() and level.value() == 1 and detail == original and not events
        if locale == "en-US":
            assert "Diffusive Haze" in check.text() and "暗" not in stat.text()
        if locale == "zh-CN":
            assert "弥散性的朦白" in check.text() and stat.text() == "暗属性伤害"
