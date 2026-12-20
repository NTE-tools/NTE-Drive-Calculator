# 用正式控件声明验证外语下的状态回读、辅助名称、参数和原生身份隔离。
from dataclasses import replace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QMessageBox

from src.domain.localization.catalog import make_catalog
from src.domain.preferences.plugin_controls import parse_control_catalog
from src.features.plugins.control_card import ControlCard, confirm_action
from src.features.plugins.page import PluginsPage
from src.integrations.preferences.locale_files import bundled_text_catalog
from tests.plugins.test_control_catalog_ui import control
from tests.plugins.test_plugins import make_service
from tests.support.auto_sync_ui_fixture import application, dispose


@pytest.fixture
def translated():
    application()
    return make_catalog(dict(
        format_version=1, catalog_id="nte-ui", locale="en-US", display_name="Fixture",
        messages={
            "plugins.controls.ready": "Ready", "plugins.controls.accepted": "Accepted",
            "plugins.controls.pending": "Pending", "plugins.controls.value": "{value} / {name}",
            "plugins.controls.range": "{description}: {minimum} to {maximum}",
            "plugins.controls.apply": "Apply {name}",
            "plugins.controls.confirm": "{description} - {name}?",
            "plugins.controls.confirm_title": "Confirm",
            "plugins.status.waiting_scene": "Waiting for screen",
            "plugins.controls.external": "Enabled externally",
            "plugins.status.load_failed": "Failed to load",
        },
    ), base=bundled_text_catalog())


def declared(kind, value, **more):
    row = control("combat.test_indicator", kind, "游戏内已启用", value, **more)
    row.update(description="等待应用", group="replay")
    return parse_control_catalog({"version": 1, "managed": [], "controls": [row]})[0]


def test_status_readback_and_accessibility_use_same_translation(translated):
    item = declared("status", "已就绪")
    card = ControlCard(item, translated)
    writes = Mock()
    card.submitted.connect(writes)
    try:
        for raw, shown in [("已就绪", "Ready"), ("已受理", "Accepted"), ("未登记 & A", "未登记 & A")]:
            latest = replace(item, value=raw)
            card.sync(latest, value=raw, editable=False, raw_status="已就绪")
            assert card.widget.text() == shown
            assert card.widget.accessibleName() == f"{shown} / Enabled externally"
            assert card.widget.accessibleDescription() == "Pending"
            assert card.control.value == raw
        writes.assert_not_called()
    finally:
        dispose(card)


@pytest.mark.parametrize("kind", ["choice", "integer"])
def test_translated_options_submit_only_number_and_original_binding(translated, kind):
    options = (dict(choices=[dict(value=1, label="已就绪"), dict(value=7, label="已受理")])
               if kind == "choice" else dict(min=0, max=10))
    item = declared(kind, 1, **options)
    card = ControlCard(item, translated)
    events = []
    card.submitted.connect(lambda sender, value: events.append((sender.control.binding, value)))
    try:
        card.sync(item, value=1, editable=True, raw_status="已就绪")
        assert card.apply_button.accessibleName() == "Apply Enabled externally"
        if kind == "choice":
            assert card.widget.currentText() == "Ready"
            card.widget.setCurrentIndex(1)
            assert card.widget.currentText() == "Accepted"
        else:
            assert card.widget.accessibleDescription() == "Pending: 0 to 10"
            card.widget.setValue(7)
        assert not events
        card.apply_button.click()
        assert events == [("instance/1", 7)]
    finally:
        dispose(card)


def test_confirmation_follows_current_text_not_old_control_id(translated, monkeypatch):
    item = replace(declared("action", None), title="本次声明的新标题")
    seen = []

    def inspect(box):
        seen.append((box.windowTitle(), box.text()))
        return QMessageBox.Cancel

    monkeypatch.setattr(QMessageBox, "exec", inspect)
    assert not confirm_action(None, item, translated)
    assert seen == [("Confirm", "Pending - 本次声明的新标题?")]


def test_settings_feedback_and_waiting_badge_use_frozen_catalog(translated, tmp_path):
    service, session, _, _ = make_service(tmp_path)
    page = PluginsPage(service=service, request_apply=lambda: None, show_detection=lambda: None,
                       text_catalog=translated)
    item = declared("toggle", True, waiting="等待可操作场景")
    card = ControlCard(item, translated)
    try:
        service.load_error = "插件设置读取失败，当前均已关闭；重新保存设置后恢复。"
        page.refresh()
        assert page.notice.text() == "Failed to load"
        page._set_badge(card.status, item.waiting, "active", item.waiting, translated)
        assert card.status.accessibleName() == "Waiting for screen"
        assert item.waiting == "等待可操作场景"
    finally:
        dispose(card)
        dispose(page)
        session.close()
