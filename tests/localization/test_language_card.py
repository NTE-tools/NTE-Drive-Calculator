# 验证真实语言设置控件、长纯文本、非阻塞提交与关闭，组件和游戏不参与。
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import json
import ctypes
import os
import threading
import time

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox, QPushButton, QWidget

from src.app.theme import apply_app_theme
from src.features.settings.language.widget import LanguageSettingsWidget
from src.features.settings.page import build_tool_settings_card
from src.integrations.preferences.json_store import LocalPreferencesStore
from src.integrations.preferences.locale_files import LocaleFiles
from src.services.preferences.language_settings_service import LanguageSettingsService
from src.services.preferences.global_theme_settings_service import GlobalThemeSettingsService
from src.ui.main_window.main_window_theme_mixin import MainWindowThemeMixin
from src.ui.main_window.main_window_data_mixin import MainWindowDataMixin

ROOT = Path(__file__).resolve().parents[2]
NTE_TEST_TIER = "core"


@pytest.fixture(scope="session")
def app():
    result = QApplication.instance() or QApplication([])
    result.setQuitOnLastWindowClosed(False)
    # Windows offscreen 不一定枚举系统字体；使用本机字体验证实际中文字形尺寸，
    # 避免“全是缺字方框”的假截图及错误布局度量，不改生产字体或引入测试字体副本。
    if os.name == "nt" and "Microsoft YaHei UI" not in QFontDatabase.families():
        fonts = Path(os.environ["WINDIR"]) / "Fonts"
        for name in ("msyh.ttc", "segoeui.ttf"):
            QFontDatabase.addApplicationFontFromData((fonts / name).read_bytes())
    return result


def wait_for(app, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError("synthetic language operation did not settle")


@pytest.fixture
def service(tmp_path):
    return LanguageSettingsService(LocalPreferencesStore(tmp_path / "config/global_ui_preferences.json"),
                                   LocaleFiles(ROOT / "assets/locales", tmp_path / "config/locales"))


def retire(app, card):
    wait_for(app, lambda: not card.is_running())
    card.close()
    card.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def test_import_then_activate_and_switch_back_without_restart(app, service, monkeypatch):
    sample = ROOT / "docs/examples/locales/qps-ploc.json"
    card = LanguageSettingsWidget(service)
    card.show()
    active = service.startup().catalog
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(sample), ""))
    try:
        assert [button.text() for button in card.findChildren(QPushButton)] == ["导入"]
        assert card.install_button.accessibleName() == "导入文本补丁"
        texts = [label.text() for label in card.findChildren(QLabel)]
        assert service.startup().catalog.render("settings.language.scope") not in texts
        assert service.startup().catalog.render("settings.language.restart") not in texts
        QTest.mouseClick(card.install_button, Qt.LeftButton)
        wait_for(app, lambda: not card.is_running())
        assert service.preferred_locale() == "zh-CN"
        assert card.combo.currentData() == "zh-CN"
        assert "已安装" in card.status.text()
        bad = service.preferences.path.parent / "bad-catalog.json"
        malformed_locale = json.loads(sample.read_text(encoding="utf-8"))
        malformed_locale["locale"] = "qps-Ploc"
        for data in ("broken", json.dumps(malformed_locale)):
            bad.write_text(data, encoding="utf-8")
            monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(bad), ""))
            QTest.mouseClick(card.install_button, Qt.LeftButton)
            wait_for(app, lambda: not card.is_running())
            assert "补丁缺失或格式有误" in card.status.text()
            assert card.combo.currentData() == "zh-CN"
            assert service.preferred_locale() == "zh-CN"
        card.combo.setCurrentIndex(card.combo.findData("qps-ploc"))
        card.combo.activated.emit(card.combo.currentIndex())
        wait_for(app, lambda: not card.is_running())
        assert service.preferences.read()["locale"] == "qps-ploc"
        assert service.startup().catalog.locale == "qps-ploc"
        card.combo.setCurrentIndex(card.combo.findData("zh-CN"))
        card.combo.activated.emit(card.combo.currentIndex())
        wait_for(app, lambda: not card.is_running())
        assert service.preferences.read()["locale"] == "zh-CN"
        assert (service.files.patch_dir / "qps-ploc.json").is_file()
        assert service.startup().catalog is active
    finally:
        retire(app, card)


@pytest.mark.parametrize("theme", ["black"])
def test_pseudo_language_plain_text_keyboard_and_visible_controls(app, service, theme):
    service.install(ROOT / "docs/examples/locales/qps-ploc.json")
    service.select("qps-ploc")
    restarted = LanguageSettingsService(service.preferences, service.files)
    apply_app_theme(app, theme)
    window = SimpleNamespace(
        _card=lambda title: MainWindowDataMixin._card(None, title),
        _log_enabled=False, _toggle_log=lambda _value: None,
        _refresh_log_session_status=lambda: None, _theme_preference=theme,
        _set_theme_preference=lambda _theme: False,
    )
    tools = build_tool_settings_card(window)
    assert tools.findChild(LanguageSettingsWidget) is None
    card = LanguageSettingsWidget(restarted)
    card.resize(200, card.sizeHint().height())
    card.show()
    try:
        app.processEvents()
        assert card.combo.currentData() == "qps-ploc"
        assert all(label.textFormat() == Qt.PlainText for label in card.findChildren(QLabel))
        card.combo.setFocus()
        QTest.keyClick(card.combo, Qt.Key_Home)
        wait_for(app, lambda: not card.is_running())
        assert restarted.preferences.read()["locale"] == "zh-CN"
        for widget in (card.combo, card.install_button):
            assert widget.isVisible() and widget.isEnabled()
            assert card.contentsRect().contains(widget.geometry())
    finally:
        retire(app, card)
        tools.close()
        tools.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        apply_app_theme(app, "black")


def test_blocked_file_commit_keeps_event_loop_alive_and_defers_close(app, service):
    entered, release = threading.Event(), threading.Event()
    original = service.select
    def blocked(locale):
        entered.set()
        assert release.wait(5)
        return original(locale)
    service.select = blocked
    card = LanguageSettingsWidget(service)
    card.show()
    ticks = []
    timer = QTimer()
    timer.setInterval(5)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    try:
        card.combo.activated.emit(card.combo.currentIndex())
        wait_for(app, entered.is_set)
        assert not card.combo.isEnabled()
        wait_for(app, lambda: len(ticks) >= 3)
        card.close()
        assert card.isVisible() and card.is_running()
        release.set()
        wait_for(app, lambda: not card.is_running())
        assert not card.isVisible()
        assert service.preferences.read()["locale"] == "zh-CN"
    finally:
        release.set()
        timer.stop()
        retire(app, card)


class RestartOwner(MainWindowThemeMixin, QWidget):
    """复用真实重启入口，但所有进程启动和退出副作用在测试中替换。"""


def test_restart_waits_for_language_commit_without_starting_process(app, service, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = service.select
    def blocked(locale):
        entered.set()
        assert release.wait(5)
        return original(locale)
    service.select = blocked
    owner = RestartOwner()
    owner.app_context = SimpleNamespace(paths=SimpleNamespace(app_dir=ROOT))
    card = LanguageSettingsWidget(service, owner)
    owner._theme_preference = "black"
    owner._global_theme_settings = GlobalThemeSettingsService(service.preferences.path, store=service.preferences)
    calls = []
    def confirm():
        calls.append("confirm")
        return True
    owner._prompt_restart_for_theme_change = confirm
    def launch(*_args):
        calls.append("launch")
        return 64
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(shell32=SimpleNamespace(ShellExecuteW=launch)), raising=False)
    monkeypatch.setattr(QApplication, "quit", lambda: calls.append("quit"))
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: calls.append("wait"))
    try:
        card.combo.activated.emit(card.combo.currentIndex())
        wait_for(app, entered.is_set)
        assert owner._set_theme_preference("dark") is False
        assert not service.preferences.path.exists()
        assert owner._theme_preference == "black"
        assert owner._restart_application_as_admin() is False
        assert calls == ["wait", "wait"]
        release.set()
        wait_for(app, lambda: not card.is_running())
        assert service.preferences.read()["locale"] == "zh-CN"
        # 确认窗口中的新提交同样须阻止保存及启动；已存在的偏好原件保持字节相同。
        saved = service.preferences.path.read_bytes()
        entered.clear(); release.clear()
        def confirm_with_commit():
            calls.append("confirm")
            card.combo.activated.emit(card.combo.currentIndex())
            return True
        owner._prompt_restart_for_theme_change = confirm_with_commit
        assert owner._set_theme_preference("dark") is False
        assert owner._theme_preference == "black"
        assert service.preferences.path.read_bytes() == saved
        assert "launch" not in calls and "quit" not in calls
        release.set()
        wait_for(app, lambda: not card.is_running())
        owner._prompt_restart_for_theme_change = confirm
        assert owner._set_theme_preference("dark") is True
        assert service.preferences.read() == {"locale": "zh-CN", "theme": "dark"}
        assert calls == ["wait", "wait", "confirm", "wait", "confirm", "launch", "quit"]
    finally:
        release.set()
        retire(app, card)
        owner.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_live_switch_refreshes_open_widgets_preserving_id_draft_and_signals(app, service, tmp_path):
    from PySide6.QtWidgets import QComboBox, QLineEdit, QTableWidget, QTabWidget
    from src.ui.common.display_projection import set_display_catalog
    from src.ui.common.live_language import LiveCatalog, refresh_language

    window = QWidget()
    window.text_catalog = LiveCatalog(service.startup().catalog)
    window.app_context = SimpleNamespace(paths=SimpleNamespace(static_database_path=tmp_path / "missing"))
    window._nav_buttons = {}
    set_display_catalog(window.text_catalog.current)
    card = LanguageSettingsWidget(service, window)
    card.changed.connect(lambda c: refresh_language(window, c))
    key = "navigation.page.home"
    initial = service.files.base.render(key)
    label = QLabel(window.text_catalog.render(key), window)
    literal = QPushButton(initial, window)
    combo = QComboBox(window)
    combo.addItem(initial, initial)
    draft = QLineEdit(window)
    draft.setText(initial)
    draft.setPlaceholderText(initial)
    tabs = QTabWidget(window)
    tabs.addTab(QWidget(), initial)
    table = QTableWidget(1, 1, window)
    table.setHorizontalHeaderLabels([initial])
    changes = []
    combo.currentTextChanged.connect(changes.append)
    try:
        for locale in ("en-US", "ko-KR", "zh-Hant", "zh-CN"):
            card.combo.setCurrentIndex(card.combo.findData(locale))
            card.combo.activated.emit(card.combo.currentIndex())
            wait_for(app, lambda: not card.is_running())
            expected = service.files.load(locale).render(key)
            assert label.text() == literal.text() == expected
            assert combo.currentText() == tabs.tabText(0) == table.horizontalHeaderItem(0).text() == expected
            assert draft.placeholderText() == expected
            assert draft.text() == combo.currentData() == initial
            assert not changes
            assert window.text_catalog.render(key) == expected
    finally:
        retire(app, card)
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        set_display_catalog(None)


def test_sidebar_live_switch_and_active_override_on_real_navigation(app, service, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMainWindow
    from src.ui.common.display_projection import set_display_catalog
    from src.ui.common.live_language import LiveCatalog
    from src.ui.common.text_catalog import TextActionButton
    from src.ui.main_window import main_window_navigation_mixin as nav

    class Shell(nav.MainWindowNavigationMixin, QMainWindow):
        def noop(self, *_):
            pass

        _tb_press = _tb_move = _tb_release = _tb_dbl = _toggle_max = request_window_close = noop
        _on_account_combo_changed = _manage_accounts = _clear_log = _refresh_account_combo = noop

    window = Shell()
    window._language_settings = service
    window.text_catalog = LiveCatalog(service.startup().catalog)
    window.app_context = SimpleNamespace(paths=SimpleNamespace(static_database_path=tmp_path / "missing"))
    window.calc_update_controller = SimpleNamespace(open_sponsor_plan_dialog=window.noop)
    window.onboarding_guide = SimpleNamespace(show=window.noop)
    monkeypatch.setattr(nav, "NAV_ITEMS", (nav.NAV_ITEMS[0],))
    key = "navigation.page.home"
    monkeypatch.setattr(window, nav.NAV_ITEMS[0].page_builder, lambda: TextActionButton(window.text_catalog.render(key)),
                        raising=False)
    set_display_catalog(window.text_catalog.current)
    try:
        window._build_ui()
        window.resize(1150, 760)
        window.show()
        app.processEvents()
        page = window.stack.currentWidget()
        card = window.findChild(LanguageSettingsWidget)
        assert card.isVisible() and card.combo.width() > 0
        card.combo.setCurrentIndex(card.combo.findData("en-US"))
        card.combo.activated.emit(card.combo.currentIndex())
        wait_for(app, lambda: not card.is_running())
        assert window.topbar_title.text() == service.files.bundled("en-US").render(key)
        payload = json.loads((ROOT / "assets/locales/en-US.json").read_bytes())
        payload["ui"]["messages"] = {key: "Custom home"}
        patch = tmp_path / "override.json"
        patch.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf8")
        def choose_json(*args):
            assert args[-1].endswith("(*.json)") and "*.zip" not in args[-1]
            return str(patch), ""
        monkeypatch.setattr(QFileDialog, "getOpenFileName", choose_json)
        QTest.mouseClick(card.install_button, Qt.LeftButton)
        wait_for(app, lambda: not card.is_running())
        assert window.topbar_title.text() == window._nav_buttons["home"].text().strip() == "Custom home"
        assert window.stack.currentWidget() is page and page.accessibleName() == "Custom home"
        assert card.combo.count() == 4
        assert service.startup().catalog.render(key) == "Custom home"
        assert service.files.bundled("en-US").render(key) != "Custom home"
    finally:
        for child in window.findChildren(LanguageSettingsWidget):
            wait_for(app, lambda: not child.is_running())
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        set_display_catalog(None)


def test_role_tab_affinity_and_inline_import_four_languages(app, service, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLineEdit, QVBoxLayout
    from src.features.official_role import role_shell
    from src.features.official_role.editing import growth_fields
    from src.ui.common.live_language import LiveCatalog, refresh_language
    from src.ui.common.display_projection import set_display_catalog

    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "locales")
    window = QWidget()
    window.text_catalog = LiveCatalog(files.base)
    window._language_excluded = frozenset()
    window._nav_buttons = {}
    window.my_role_form_widget = window
    window.my_role_form_layout = QVBoxLayout(window)
    window.official_role_search = QLineEdit(window)
    monkeypatch.setattr(role_shell, "_populate_role_tab", lambda *_: None)
    monkeypatch.setattr(role_shell, "bind_persistent_tab_order", lambda *a, **k: None)
    card = LanguageSettingsWidget(service)
    card.resize(200, card.sizeHint().height())
    card.show()
    set_display_catalog(files.base)
    try:
        role_shell._apply_role_index(window, [{"character_id": 1010, "name_zh": "娜娜莉"},
                                               {"character_id": 99999, "name_zh": "Other"}])
        tabs = window.official_role_tabs
        tabs.tabBar().moveTab(0, 1)
        profile = {"character_level": 80, "breakthrough_stage": 6, "likeability_level_10_enabled": True}
        detail = {"character": {"character_id": 1010, "name_zh": "娜娜莉"}, "profile": profile,
                  "attributes": {"Crit": {"display_name_zh": "暴击率", "show_percent": True}},
                  "likeability_bonus": {"properties": [{"property_id": "Crit", "value": .04}]},
                  "growth_rows": [{"level": 80, "breakthrough_stage": 6}]}
        editor = {"detail": detail}
        group = growth_fields._build_base_group(window, 1010, detail, editor)
        window.my_role_form_layout.addWidget(group)
        for locale, name, stat in [("en-US", "Nanally", "CRIT Rate"), ("ko-KR", "나나리", "치명 확률"),
                                   ("zh-Hant", "娜娜莉", "暴擊率"), ("zh-CN", "娜娜莉", "暴击率")]:
            catalog = files.load(locale)
            refresh_language(window, catalog)
            assert tabs.tabText(1) == name and tabs.tabBar().tabData(1) == 1010
            box = editor["likeability_level_10"]
            assert stat + " +4%" in box.text() and box.isChecked()
            assert profile["likeability_level_10_enabled"] and detail["likeability_bonus"]["properties"][0]["value"] == .04
            card._catalog = catalog
            card._import_caption()
            card.combo.setCurrentIndex(card.combo.findData(locale))
            app.processEvents()
            button = card.install_button
            assert card.combo.geometry().right() < button.x()
            assert abs(card.combo.geometry().center().y() - button.geometry().center().y()) <= 1
            assert button.fontMetrics().horizontalAdvance(button.text()) + 8 <= button.width()
            assert card.combo.width() >= card.combo.fontMetrics().horizontalAdvance(card.combo.currentText()) + 24
        window.official_role_search.setText("娜娜莉")
        assert tabs.isTabVisible(1) and not tabs.isTabVisible(0)
    finally:
        set_display_catalog(None)
        retire(app, card)
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
