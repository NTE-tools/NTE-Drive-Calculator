# 从插件页验证原生控件发现、显式提交、回读、失效与键盘操作。
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QLabel, QMessageBox, QPushButton, QScrollArea, QSpinBox,
)

from src.app.theme import apply_app_theme
from src.features.plugins.page import PluginsPage
from src.integrations.preferences.locale_files import LocaleFiles
from tests.plugins.test_plugin_wooden_card import Wheel
from tests.plugins.test_plugins import make_service
from tests.support.auto_sync_ui_fixture import application, dispose


def control(key, kind, title, value, **more):
    life = {"toggle": "restore", "status": "observe"}.get(kind, "manual")
    return dict(key=key, kind=kind, group="interaction", title=title, description="原生控件说明",
                lifecycle=life, binding="instance/1", value=value, phase="idle", **more)


@pytest.fixture
def catalog_page(tmp_path):
    app = application()
    previous = (app.styleSheet(), app.palette(), app.property("nte_theme_preference"), app.property("nte_effective_theme"))
    service, session, core, policy = make_service(tmp_path)
    core.hello_result["capabilities"].append("native_plugin_controls_v1")
    original = core.call
    controls = [
        control("user.subtitle", "toggle", "字幕提示", False, waiting="等待打开字幕列表"),
        control("user.opacity", "integer", "透明度", 60, min=0, max=100),
        control("user.language", "choice", "语种", 1, choices=[dict(value=1, label="中文"), dict(value=7, label="日文")]),
        control("user.preview", "action", "预览提示", None),
        control("user.summary", "status", "连接详情", "等待提示 & 回读"),
    ]
    writes, scheduled = [], []

    def call(method, params=None, **options):
        if method != "native.plugins.controls":
            return original(method, params, **options)
        rows = controls
        if params:
            writes.append(dict(params))
            row = next(row for row in rows if row["key"] == params["key"])
            assert params["binding"] == row["binding"]
            if row["kind"] != "action":
                row["value"] = params["value"]
            if row["kind"] == "toggle":
                row["phase"] = "waiting" if row["value"] else "idle"
            rows = [row]
        return {"version": 1, "controls": deepcopy(rows), "managed": ["hud", "visibility", "quick_wheel"]}

    def flush():
        while scheduled:
            scheduled.pop()()
        page.refresh(True)
        app.processEvents()

    core.call = call
    service.observe(SimpleNamespace(game_running=True))
    page = PluginsPage(service=service, request_apply=lambda: scheduled.append(service.apply_current),
                       show_detection=lambda: None)
    try:
        page.resize(620, 530)
        page.show()
        page.discover()
        assert not writes
        flush()
        yield SimpleNamespace(page=page, service=service, rows=controls, core=core, writes=writes,
                              policy=policy, flush=flush)
    finally:
        dispose(page)
        session.close()
        app.setStyleSheet(previous[0])
        app.setPalette(previous[1])
        app.setProperty("nte_theme_preference", previous[2])
        app.setProperty("nte_effective_theme", previous[3])


def refresh(fixture):
    fixture.page.refresh_button.click()
    fixture.flush()


def visible_switches(page):
    return {
        widget.objectName().removeprefix("plugin_")
        for widget in page.findChildren(QCheckBox)
        if widget.isVisible() and widget.objectName().startswith("plugin_")
    }


@pytest.mark.parametrize("with_catalog", [False, True])
def test_absent_or_empty_catalog_never_creates_extra_controls(tmp_path, with_catalog):
    app = application()
    service, session, core, _ = make_service(tmp_path)
    if with_catalog:
        core.hello_result["capabilities"].append("native_plugin_controls_v1")
    calls = []
    original = core.call

    def call(method, params=None, **options):
        if method != "native.plugins.controls":
            return original(method, params, **options)
        calls.append(params)
        return {"version": 1, "controls": [], "managed": ["hud", "visibility", "quick_wheel"]}

    core.call = call
    wheel = Wheel()
    page = PluginsPage(service=service, quick_wheel=wheel, request_apply=service.apply_current,
                       show_detection=lambda: None)
    try:
        page.show()
        app.processEvents()
        dedicated = {"cooldown", "enemy_bars", "visibility", "quick_wheel"}
        assert visible_switches(page) == dedicated
        service.observe(SimpleNamespace(game_running=True))
        page.discover()
        app.processEvents()
        assert visible_switches(page) == dedicated
        assert calls == ([{}] if with_catalog else [])
        assert not {"战斗回放", "游戏交互"}.intersection(
            label.text() for label in page.findChildren(QLabel) if label.isVisible()
        )
    finally:
        dispose(page)
        session.close()
        wheel.deleteLater()


def test_catalog_uses_only_declared_keys_and_text(catalog_page):
    f = catalog_page
    removed = ("combat.demo_console", "combat.sync_demo", "user.decompose_select", "user.equip_preset")
    f.rows[:] = [control(key, "toggle", "旧控件", True) for key in removed]
    for row in f.rows[:2]:
        row["group"] = "replay"
    refresh(f)
    dedicated = {"cooldown", "enemy_bars", "visibility"}
    assert visible_switches(f.page) == dedicated
    assert not f.writes
    for key in removed:
        assert not f.page.findChild(QCheckBox, "plugin_" + key)
    declared = {"combat.test_panel": "提示入口", "user.test_pick": "选择入口"}
    f.rows.extend(control(key, "toggle", title, False) for key, title in declared.items())
    f.rows[-2]["group"] = "replay"
    refresh(f)
    assert visible_switches(f.page) == dedicated | set(declared)
    for key, title in declared.items():
        assert f.page.findChild(QCheckBox, "plugin_" + key).accessibleName() == title
    f.rows.pop()
    refresh(f)
    assert visible_switches(f.page) == dedicated | {"combat.test_panel"}
    assert not f.writes


def test_dynamic_switch_only_writes_from_user_input_and_respects_permissions(catalog_page):
    f = catalog_page
    key = "user.subtitle"
    toggle = f.page.findChild(QCheckBox, "plugin_" + key)
    assert toggle.accessibleName() == "字幕提示"
    assert f.page.findChild(QCheckBox, "plugin_cooldown")
    assert not f.writes
    toggle.setFocus()
    QTest.keyClick(toggle, Qt.Key_Space)
    assert not f.writes  # 页面仅入队，等后台应用。
    f.flush()
    assert f.writes == [dict(key=key, binding="instance/1", value=True)]
    assert "等待打开字幕列表" in {label.text() for label in f.page.findChildren(QLabel)}
    f.rows[0]["phase"] = "active"
    refresh(f)
    assert toggle.isChecked() and toggle.hasFocus()
    assert len(f.writes) == 1
    QTest.mouseClick(toggle, Qt.LeftButton, Qt.NoModifier, QPoint(toggle.width() * 3 // 4, toggle.height() // 2))
    f.flush()
    assert f.writes[-1]["value"] is False
    f.policy.settings.paused = True
    f.page.refresh()
    assert not f.page.findChild(QSpinBox, "plugin_user.opacity").isEnabled()
    assert not f.page.findChild(QPushButton, "plugin_user.preview").isEnabled()


def test_long_translation_keeps_the_switch_and_its_caption_clickable(tmp_path):
    app = application()
    base = Path(__file__).resolve().parents[2]
    catalog = LocaleFiles(base / "assets/locales", base / "docs/examples/locales").load("qps-ploc")
    service, session, _, _ = make_service(tmp_path)
    page = PluginsPage(service=service, text_catalog=catalog, request_apply=lambda: None, show_detection=lambda: None)
    try:
        page.resize(560, 640)
        page.show()
        app.processEvents()
        switch = page.findChild(QCheckBox, "plugin_cooldown")
        assert page.findChild(QScrollArea).horizontalScrollBar().maximum() == 0
        QTest.mouseClick(switch, Qt.LeftButton, Qt.NoModifier, QPoint(switch.width() * 3 // 4, switch.height() // 2))
        assert service.settings.cooldown
    finally:
        dispose(page)
        session.close()


def test_external_on_switch_closes_and_reopens_in_one_click(catalog_page):
    f = catalog_page
    item = f.rows[0]
    item.update(value=True, phase="active")
    refresh(f)
    toggle = f.page.findChild(QCheckBox, "plugin_" + item["key"])
    assert not f.writes and toggle.isChecked() and toggle.text() == "已开启"
    assert "游戏内已启用" in {label.text() for label in f.page.findChildren(QLabel)}
    # 只接收上次确认的状态；发出请求不能把结果提前画到开关上。
    toggle.setFocus()
    QTest.keyClick(toggle, Qt.Key_Space)
    application().processEvents()
    assert not toggle.isEnabled() and toggle.isChecked() and not f.writes
    assert "等待确认" in {label.text() for label in f.page.findChildren(QLabel)}
    toggle.click()
    f.flush()
    assert f.writes == [dict(key=item["key"], binding=item["binding"], value=False)]
    assert not toggle.isChecked() and toggle.text() == "已关闭" and toggle.hasFocus()
    toggle.click()
    assert not toggle.isEnabled() and not toggle.isChecked()
    f.flush()
    assert [row["value"] for row in f.writes] == [False, True]
    assert toggle.isChecked() and toggle.text() == "已开启"
    assert item["waiting"] in {label.text() for label in f.page.findChildren(QLabel)}
    refresh(f)
    assert len(f.writes) == 2


def test_unconfirmed_toggle_does_not_overwrite_focus_or_retry(catalog_page):
    f = catalog_page
    toggle = f.page.findChild(QCheckBox, "plugin_user.subtitle")
    other = f.page.findChild(QComboBox, "plugin_user.language")
    toggle.setFocus()
    QTest.keyClick(toggle, Qt.Key_Space)
    assert not toggle.isEnabled() and not toggle.isChecked()
    other.setFocus()
    f.flush()
    assert other.hasFocus() and toggle.isChecked()
    f.rows[0]["kind"] = "unsupported"
    refresh(f)
    assert not toggle.isEnabled() and toggle.isChecked()
    assert f.page.notice.text() == "插件目录未确认，请刷新。"
    assert "状态未确认" in {label.text() for label in f.page.findChildren(QLabel)}
    toggle.click()
    f.flush()
    assert len(f.writes) == 1


def test_manual_retry_requires_a_fresh_read_after_an_uncertain_close(catalog_page):
    f = catalog_page
    f.rows[0].update(value=True, phase="active")
    refresh(f)
    toggle = f.page.findChild(QCheckBox, "plugin_user.subtitle")
    send = f.core.call

    def lose_reply(method, params=None, **kw):
        if method == "native.plugins.controls" and params:
            f.writes.append(dict(params))
            raise TimeoutError
        return send(method, params, **kw)

    f.core.call = lose_reply
    toggle.click()
    f.flush()
    assert not toggle.isEnabled() and toggle.isChecked() and len(f.writes) == 1
    f.core.call = send
    refresh(f)
    assert toggle.isEnabled() and toggle.isChecked() and len(f.writes) == 1
    assert "上次切换未确认" in {label.text() for label in f.page.findChildren(QLabel)}
    toggle.click()
    f.flush()
    assert not toggle.isChecked() and [row["value"] for row in f.writes] == [False, False]


def test_readback_alone_never_changes_the_game(catalog_page):
    f = catalog_page
    toggle = f.page.findChild(QCheckBox, "plugin_user.subtitle")
    for value in (True, False, True):
        f.rows[0].update(value=value, phase="active" if value else "idle")
        refresh(f)
        assert toggle.isChecked() is value
        assert toggle.text() == ("已开启" if value else "已关闭")
    assert not f.writes


def test_discovery_lifetime_follows_the_visible_page(catalog_page):
    f = catalog_page
    f.policy.allowed = lambda key, **kw: key != "native_sync"
    refresh(f)
    assert f.service.can_update_control("user.subtitle")
    f.page.hide()
    f.flush()
    assert not f.service.can_update_control("user.subtitle")
    f.page.show()
    f.flush()
    assert f.service.can_update_control("user.subtitle")
    assert not f.writes


def test_manual_controls_preserve_drafts_until_explicit_apply(catalog_page):
    f = catalog_page
    box = f.page.findChild(QSpinBox, "plugin_user.opacity")
    combo = f.page.findChild(QComboBox, "plugin_user.language")
    assert (box.minimum(), box.maximum(), box.value()) == (0, 100, 60)
    assert "0–100" in box.accessibleDescription()
    assert combo.currentData() == 1
    box.setFocus()
    box.selectAll()
    QTest.keyClicks(box, "84")
    combo.setFocus()
    QTest.keyClick(combo, Qt.Key_Down)
    f.rows[-1]["value"] = "读回成功"
    f.rows.append(control("user.extra", "toggle", "新增项", False))
    refresh(f)
    assert box.value() == 84 and combo.currentData() == 7 and not f.writes
    assert f.page.findChild(QCheckBox, "plugin_user.extra")
    assert "读回成功" in {label.text() for label in f.page.findChildren(QLabel)}
    for key in ("user.opacity", "user.language"):
        apply_button = f.page.findChild(QPushButton, f"plugin_{key}_apply")
        assert apply_button.isEnabled()
        apply_button.click()
        f.flush()
    assert [(item["key"], item["value"]) for item in f.writes] == [("user.opacity", 84), ("user.language", 7)]
    refresh(f)
    assert len(f.writes) == 2


def test_action_requires_confirmation_and_rechecks_binding(catalog_page, monkeypatch):
    f = catalog_page
    beeps = []
    monkeypatch.setattr(QApplication, "beep", lambda: beeps.append(True))
    answer = QMessageBox.Cancel

    def confirm(dialog):
        assert dialog.textFormat() == Qt.PlainText
        assert dialog.defaultButton() == dialog.button(QMessageBox.Cancel)
        assert "预览提示" in dialog.text()
        return answer

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    button = f.page.findChild(QPushButton, "plugin_user.preview")
    button.click()
    f.flush()
    assert beeps and not f.writes
    answer = QMessageBox.Ok
    button.click()
    f.flush()
    assert f.writes == [dict(key="user.preview", binding="instance/1", value=True)]

    def reload(dialog):
        f.rows[3]["binding"] = "instance/2"
        refresh(f)
        return confirm(dialog)

    monkeypatch.setattr(QMessageBox, "exec", reload)
    refresh(f)
    button.click()
    f.flush()
    assert len(f.writes) == 1


def test_read_only_plain_text_and_retired_rows_not_clickable(catalog_page):
    f = catalog_page
    value = next(label for label in f.page.findChildren(QLabel) if label.text() == "等待提示 & 回读")
    assert value.textFormat() == Qt.PlainText
    f.rows[1]["binding"] = "instance/2"
    f.rows[1]["value"] = 58
    box = f.page.findChild(QSpinBox, "plugin_user.opacity")
    box.setValue(75)
    refresh(f)
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert f.page.findChild(QSpinBox, "plugin_user.opacity").value() == 58
    f.rows.clear()
    refresh(f)
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not f.page.findChild(QSpinBox, "plugin_user.opacity")
    assert visible_switches(f.page) == {"cooldown", "enemy_bars", "visibility"}
    assert not f.writes


@pytest.mark.parametrize("theme", ("dark", "black", "light"))
def test_dynamic_controls_accessible_in_compact_layout(catalog_page, theme):
    f = catalog_page
    app = application()
    apply_app_theme(app, theme)
    f.rows[1]["title"] = "透明度设置" * 7
    f.rows[1]["description"] = "X" * 200
    f.rows[0]["waiting"] = "等待打开字幕列表" * 6
    f.rows[2]["choices"][0]["label"] = "超长选项" * 10
    f.page.resize(460, 540)
    refresh(f)
    f.page.findChild(QCheckBox, "plugin_user.subtitle").click()
    f.flush()
    app.processEvents()
    assert f.page.findChild(QScrollArea).horizontalScrollBar().maximum() == 0
    for kind, key in [(QCheckBox, "user.subtitle"), (QSpinBox, "user.opacity"),
                      (QComboBox, "user.language"), (QPushButton, "user.preview")]:
        editor = f.page.findChild(kind, f"plugin_{key}")
        editor.setFocus()
        app.processEvents()
        assert editor.hasFocus()
        assert editor.accessibleName()
        assert f.page.rect().contains(editor.mapTo(f.page, editor.rect().center()))
    assert len(f.writes) == 1
