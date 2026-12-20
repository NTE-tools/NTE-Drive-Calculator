# 资料卡、养成数量与倒带槽位在四语热切换时保留原始身份。
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QWidget, QLabel, QToolButton

from src.domain.rewind.rewind_loadout import RewindSlotReference, RewindSlotSummary
from src.features.static_catalog.domain_pages.monsters.browse_models import BrowseCard
from src.features.static_catalog.domain_pages.monsters.widgets import ArchiveCard
from src.features.toolbox.cultivation.owned_materials import build_material_grid
from src.features.toolbox.cultivation.selectors import CultivationImageSelector
from src.features.toolbox.rewind.role_card import RewindRoleCard
from src.integrations.preferences.game_text import game_value
from src.integrations.preferences.locale_files import LocaleFiles
from src.services.progression.models import CultivationMaterial
from src.services.rewind.recommendation import RewindTargetRole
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


def test_archive(screen):
    window, live, switch = screen
    model = BrowseCard("塞润尼缇", "海特洛市", "", None, None, formal_id="Boss_07_BP")
    card = ArchiveCard(model, window, text_catalog=live)
    for locale in CYCLE:
        switch(locale)
        name = game_value(locale, "monster_catalog", ["Boss_07_BP"], "name_zh", "塞润尼缇")
        assert name in [label.text() for label in card.findChildren(QLabel)]
        assert model.formal_id == "Boss_07_BP" and model.title == "塞润尼缇"
        if locale == "en-US":
            assert name != model.title


def test_cultivation(screen):
    window, live, switch = screen
    item = CultivationMaterial("EquipmentUpMaterial_lv1", "井小屑", 73)
    grid = build_material_grid((item,), icon_lookup=lambda _: None, parent=window, text_catalog=live)
    selector = CultivationImageSelector(
        window, title="roles", description="", options=(("1003", "早雾", None), ("1004", "custom", None)),
        selected_id="1003", text_catalog=live,
    )
    for locale in CYCLE:
        switch(locale)
        name = game_value(locale, "progression_item", [item.item_id], "name_zh", "井小屑")
        labels = [label.text() for label in grid.findChildren(QLabel)]
        assert name in labels and "× 73" in labels
        assert item.name == "井小屑" and item.quantity == 73
        assert selector.selected_id() == "1003"
        role = game_value(locale, "character", [1003], "name_zh", "早雾")
        assert role in [b.text() for b in selector.findChildren(QToolButton)]


def test_rewind(screen):
    window, live, switch = screen
    ref = RewindSlotReference(1003, 7, 11)
    slot = RewindSlotSummary(ref, "用户名字", "primary", 0, 1, 93.5, "ready", "reason")
    role = RewindTargetRole(1003, "早雾", None, False, (slot,))
    custom = RewindTargetRole(1003, "早雾", None, True, (slot,))
    card = RewindRoleCard(window, role, ref, QPixmap(), catalog=live)
    other = RewindRoleCard(window, custom, ref, QPixmap(), catalog=live)
    changes = []
    card.selection_button.setChecked(True)
    card.selection_button.toggled.connect(changes.append)
    for locale in CYCLE:
        switch(locale)
        name = game_value(locale, "character", [1003], "name_zh", "早雾")
        assert card.name_label.accessibleName() == name
        assert other.name_label.accessibleName() == "早雾"
        assert card.selection_button.property("rewindCalculationScore") == 93.5
        assert "用户名字" in card.slot_button.toolTip()
        assert not changes and role.slots[0].reference == ref
        if locale == "en-US":
            assert name != role.name
