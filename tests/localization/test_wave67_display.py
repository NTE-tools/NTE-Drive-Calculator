# 核对四语说明、材料分组、战报公式和两种图片导出不改原始目标。
from dataclasses import replace
from html import unescape
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace

import pytest
from PIL import ImageDraw
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget, QLabel

from src.domain.sharing.practice_share import PracticeEntry, PracticeSharePanel
from src.features.battle_report.hits.formula_overview import _factor_caption
from src.features.inventory.equipment.sharing import loadout_share_dialog as export
from src.features.static_catalog.domain_pages.characters.skill_caption import skill_hint
from src.features.toolbox.cultivation.single.section_caption import section_caption
from src.integrations.preferences.game_text import game_value, gear_caption
from src.integrations.preferences.locale_files import LocaleFiles, enum_text
from src.integrations.sharing.loadout_share_image import share_text_translation, _hangul_font
from src.integrations.sharing.practice_share_image import render_practice_share_png
from src.services.progression.models import CultivationForkSeed
from src.services.static_catalog.characters.models import SkillDescription
from src.ui.common.display_projection import set_display_catalog
from src.ui.common.live_language import LiveCatalog, refresh_language
from tests.equipment.test_loadout_share_panel import sample_panel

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


def test_title_unlock_and_frozen_values(screen):
    window, live, switch = screen
    fork = CultivationForkSeed("fork_Arachne", "永恒圆舞曲", 60, 3)
    original = live.render("progression.planner.section.fork_upgrade", fork_name=fork.fork_name)
    heading = QLabel(window)
    heading.setText(section_caption(str(original), live, None, fork))
    assert section_caption("自定义 · 记录", live, None, fork) == "自定义 · 记录"
    factor = QLabel(window)
    factor.setText(_factor_caption(live, SimpleNamespace(label="Atk 乘区")))
    tips = []
    for ability, ordinal, field, raw in (
        ("GA_Adler_Melee", 0, "title_zh", "<Title>普通攻击：度恶</>"),
        ("GA_Lacrimosa_Melee", 3, "unlock_description_zh", "<Red>完成番外《番茄酱暴走现场实录！》后解锁</>"),
    ):
        row = replace(SkillDescription(ordinal, None, None, None, None, None, None), **{field: raw})
        action = SimpleNamespace(ability_id=ability, skill=SimpleNamespace(descriptions=(row,)), passive=None)
        label = QLabel(window)
        label.setToolTip(skill_hint(live, action))
        tips.append((ability, ordinal, field, raw, label))
    for locale in CYCLE:
        switch(locale)
        for ability, ordinal, field, raw, label in tips:
            expected = game_value(locale, "gameplay_ability_description", (ability, ordinal), field, raw)
            assert expected.split(">")[1].split("<")[0] in unescape(label.toolTip())
        assert gear_caption(locale, "fork_item", fork.fork_name) in heading.text()
        assert factor.text() == gear_caption(locale, "equipment_attribute", "攻击力")
        assert fork.fork_name == "永恒圆舞曲"


def test_png_snapshot_and_context(screen, monkeypatch):
    window, live, switch = screen
    panel = replace(sample_panel(1), role_name="早雾", slot_name="早雾", fork_name="永恒圆舞曲")
    monkeypatch.setattr(export, "build_loadout_share_panel", lambda *a, **kw: panel)
    drawn = []
    original = ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        drawn.append(text)
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    switch("en-US")
    worker = export._ShareWorker(SimpleNamespace(character_id=1003), Event(), window)
    images = []
    worker.ready.connect(lambda png, _: images.append(png))
    switch("ko-KR")
    worker.run()
    assert images and images[0].startswith(b"\x89PNG")
    assert {"ATK", "Eternal Waltz", game_value("en-US", "character", [1003], "name_zh", "早雾")} <= set(drawn)
    assert panel.role_name == panel.slot_name == "早雾" and panel.score == 246.8
    entry = PracticeEntry(1003, "早雾", fork_name="永恒圆舞曲")
    for locale in CYCLE:
        switch(locale)
        drawn.clear()
        with share_text_translation(lambda text: enum_text(live, text), catalog=live.current):
            assert render_practice_share_png(PracticeSharePanel((entry,))).startswith(b"\x89PNG")
        assert game_value(locale, "character", [1003], "name_zh", entry.name) in drawn
        if locale == "en-US":
            assert {"A", "E", "Q", "QTE"} <= set(drawn)
    assert entry.name == "早雾"
    if sys.platform == "win32":
        assert bytes(_hangul_font(24).getmask("한")) != bytes(_hangul_font(24).getmask("국"))


def test_open_guides_and_standard_actions_follow_language(screen):
    from PySide6.QtWidgets import QDialogButtonBox, QPushButton, QVBoxLayout
    from src.features.home.feature_guide import FEATURE_GUIDES, FeatureGuideDialog, add_feature_guides
    from src.features.battle_report.analysis.buff_evidence import _BuffDetailDialog
    from src.features.toolbox.cultivation.selectors import CultivationImageSelector

    window, live, switch = screen
    add_feature_guides(QVBoxLayout(window), window, lambda _: None, text_catalog=live)
    actions = window.findChildren(QPushButton)
    item = FEATURE_GUIDES[0]
    guide = FeatureGuideDialog(window, item, lambda _: None, text_catalog=live)
    selector = CultivationImageSelector(window, title=live.render("matching.role"), description="",
                                        options=(("1003", "sample", None),), selected_id="1003", text_catalog=live)
    detail = _BuffDetailDialog(window, text_catalog=live)
    for locale in CYCLE:
        switch(locale)
        window.adjustSize()
        window.layout().activate()
        for button in actions:
            assert button.width() >= button.fontMetrics().horizontalAdvance(button.text())
        assert guide.windowTitle() == enum_text(live, item.title) + live.render("ui.home.init.self_3")
        assert selector.selected_id() == "1003"
        for dialog, role, key in ((selector, QDialogButtonBox.Ok, "common.confirm"),
                                  (selector, QDialogButtonBox.Cancel, "common.cancel"),
                                  (detail, QDialogButtonBox.Close, "common.close")):
            assert dialog.findChild(QDialogButtonBox).button(role).text() == live.render(key)
