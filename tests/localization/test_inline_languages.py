# 真实页面与动态控件的离屏换语验收，使用隔离的语言目录，不接入账号。
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

from src.app.theme import apply_app_theme, current_theme_name
from src.features.battle_report.marginal.character_panel import BattleMarginalCharacterPanel
from src.features.home.feature_guide import add_feature_guides
from src.features.inventory.warehouse.controller import _page_warehouse
from src.features.official_role import role_shell
from src.features.toolbox.cultivation.controls import participation_toggle
from src.integrations.preferences.locale_files import LocaleFiles
from src.ui.common.display_projection import set_display_catalog
from src.ui.common.live_language import LiveCatalog, refresh_language
from src.ui.equipment.equipment_result_rendering import _render_results


NTE_TEST_TIER = "core"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def shell(tmp_path):
    app = QApplication.instance() or QApplication([])
    import os
    from PySide6.QtGui import QFontDatabase
    if os.name == "nt":
        for name in ("msyh.ttc", "segoeui.ttf", "malgun.ttf"):
            path = Path(os.environ["WINDIR"]) / "Fonts" / name
            if path.exists():
                QFontDatabase.addApplicationFontFromData(path.read_bytes())
    theme = current_theme_name(app)
    apply_app_theme(app, "black")
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    w = QWidget()
    w._nav_buttons = {}
    w._language_excluded = frozenset()
    w.text_catalog = LiveCatalog(files.base)
    set_display_catalog(files.base)
    try:
        yield w, files, app
    finally:
        set_display_catalog(None)
        w.close()
        w.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        apply_app_theme(app, theme)


def test_switch_generated_text(shell):
    w, files, app = shell
    w.result_card = w
    w.result_content_layout = QVBoxLayout(w)
    w._locked_role_names = ["娜娜莉"]
    w.roles_db = {}
    _render_results(w, {"薄荷": {}})
    labels = w.findChildren(QLabel)
    panel = BattleMarginalCharacterPanel(text_catalog=w.text_catalog)
    w.result_content_layout.addWidget(panel)
    panel.render(SimpleNamespace(stats=[]), [], current_element_property="DamageUpChaosBase")
    toggle = participation_toggle(w, "角色养成")
    w.show()
    for loc in ("en-US", "ko-KR", "zh-Hant", "zh-CN", "en-US"):
        catalog = files.load(loc)
        refresh_language(w, catalog)
        app.processEvents()
        assert toggle.isChecked()
        assert panel.table.item(0, 0).text() == catalog.render(
            "auto.features.battle_report.marginal.character_panel.render.bd3e25e7")
        if loc == "en-US":
            assert "Nanally" in labels[0].text() and "Mint" in labels[1].text()
            assert "No savable" in labels[1].text()
            assert "Chaos DMG" in panel.table.horizontalHeaderItem(4).text()
            assert "Universal DMG Bonus" in panel.table.horizontalHeaderItem(3).text()
            assert "Included" in toggle.toolTip()
            toggle.setChecked(False)
            assert "点击" not in toggle.toolTip()
            toggle.setChecked(True)
        if loc == "zh-CN":
            assert "娜娜莉" in labels[0].text() and "薄荷" in labels[1].text()
        assert w._locked_role_names == ["娜娜莉"]


def test_single_row(shell, monkeypatch):
    w, files, app = shell
    monkeypatch.setattr(role_shell, "_refresh_my_role", lambda *_: None)
    for name in ("_open_warehouse_state_manager", "_save_warehouse_state_changes", "_apply_warehouse_filters",
                 "_on_warehouse_selection_changed", "_toggle_warehouse_item_state", "_show_warehouse_item_identification"):
        setattr(w, name, lambda *_: None)
    host = QVBoxLayout(w)
    host.setContentsMargins(0, 0, 0, 0)
    guides = QWidget(w)
    add_feature_guides(QVBoxLayout(guides), guides, lambda *_: None, text_catalog=w.text_catalog)
    warehouse = _page_warehouse(w)
    role = role_shell._page_my_role(w)
    w.warehouse_summary.setText(w.text_catalog.render(
        "warehouse.page.apply_warehouse_filters.warehouse_summary.state", value=1486, total=1486))
    w.warehouse_selection_label.setText(w.text_catalog.render(
        "warehouse.page.on_warehouse_selection_changed.warehouse_selection_label.state", count=1486))
    from PySide6.QtWidgets import QStackedWidget
    stack = QStackedWidget(w)
    host.addWidget(stack)
    for page in (guides, warehouse, role):
        stack.addWidget(page)
    w.show()
    groups = [
        guides.findChildren(QPushButton),
        [w.warehouse_summary, w.warehouse_selection_label, w.warehouse_normal_btn,
         w.warehouse_lock_btn, w.warehouse_discard_btn, w.warehouse_manage_btn,
         w.warehouse_clear_btn, w.warehouse_save_btn],
        [w.official_role_search, w.official_role_world_attack, w.official_role_world_crit_damage,
         w.official_role_world_defense, *role.findChildren(QPushButton)[:6]],
    ]
    w.official_role_search.setText("draft")
    # 不压缩原版控件。比工具栏自然最小宽度更窄时，另行记录实际所需空间。
    for px, py in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
        scale = w.devicePixelRatioF()
        width, height = round(px / scale), round(py / scale)
        for page, widgets in zip((guides, warehouse, role), groups, strict=True):
            stack.setCurrentWidget(page)
            w.resize(min(1260, width) - 200, max(360, height - 96))
            for loc in ("zh-CN", "en-US", "ko-KR", "zh-Hant", "zh-CN"):
                catalog = files.load(loc)
                refresh_language(w, catalog)
                app.processEvents()
                app.processEvents()
                assert page.isVisible() and not page.grab().isNull()
                assert len(widgets) >= 6
                rects = [x.rect().translated(x.mapTo(page, x.rect().topLeft())) for x in widgets]
                assert max(r.top() for r in rects) <= min(r.bottom() for r in rects), (loc, width, rects)
                assert all(page.rect().contains(r) for r in rects), (loc, width, rects)
                assert all(not a.intersects(b) for a, b in zip(rects, rects[1:]))
                if width >= 1200:
                    assert w.width() <= min(1260, width) - 200
                for x in widgets:
                    if isinstance(x, QPushButton):
                        assert x.text() and "…" not in x.text()
                        assert x.width() >= x.fontMetrics().horizontalAdvance(x.text()) + 4, (loc, x.text())
                        assert x.parentWidget() is page
                if page is guides:
                    assert [button.text() for button in widgets] == [
                        catalog.render("home.short." + key)
                        for key in ("calc", "gear", "lock", "appraise", "rewind", "margin")
                    ]
                if page is warehouse:
                    assert w.warehouse_clear_btn.text() == catalog.render("warehouse.draft.clear")
                    assert "1486" in w.warehouse_summary.text()
                if page is role:
                    assert w.official_role_search.text() == "draft"
                    assert w.official_role_search.width() >= w.official_role_search.minimumSizeHint().width()
                    assert w.official_role_world_attack.width() >= w.official_role_world_attack.minimumWidth()


def test_extra_language_from_resources(tmp_path, monkeypatch):
    import json
    from src.integrations.preferences import game_text, locale_files

    assets = tmp_path / "assets"
    (assets / "locales").mkdir(parents=True)
    base = (ROOT / "assets/locales/zh-CN.json").read_bytes()
    (assets / "locales/zh-CN.json").write_bytes(base)
    patch = json.loads(base)
    patch.update(locale="fr-FR", display_name="Français")
    patch["ui"]["messages"]["home.short.calc"] = "Calcul"
    patch["game"] = dict(messages={'["character","1010","name_zh"]': ["娜娜莉", "Nanally"]}, overrides={})
    (assets / "locales/fr-FR.json").write_text(json.dumps(patch, ensure_ascii=False), encoding="utf8")
    (assets / "language_sources.json").write_text('{"fr-FR":"fr"}', encoding="utf8")
    monkeypatch.setattr(locale_files, "bundled_root", lambda: tmp_path)
    monkeypatch.setattr(game_text, "bundled_root", lambda: tmp_path)
    sources = locale_files._language_sources()
    monkeypatch.setattr(locale_files, "BUNDLED_PATCHES", {k: f"assets/locales/{k}.json" for k in sources})
    monkeypatch.setattr(game_text, "LANGUAGE_SOURCES", sources)
    files = LocaleFiles(assets / "locales", tmp_path / "patches")
    try:
        assert files.load("fr-FR").render("home.short.calc") == "Calcul"
        assert game_text.game_value("fr-FR", "character", (1010,), "name_zh", "娜娜莉") == "Nanally"
        assert game_text.game_value("fr-FR", "character", (1010,), "name_zh", "Other") == "Other"
    finally:
        game_text._messages.cache_clear()
