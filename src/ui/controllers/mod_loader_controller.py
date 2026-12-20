# 处理设置页中的原生组件加载意图，记录只属于本机工作模式。
"""加载方式只记录本机意图；启动与清理复用正式模式 owner。"""
from __future__ import annotations

from src.ui.common.enum_text import ui_enum_text
from src.ui.common.text_catalog import plain_tooltip, resolve_text_catalog
from typing import Any

from PySide6.QtWidgets import QMessageBox
from shiboken6 import isValid

from src.integrations.components.environment import (
    EquipmentPluginDeploymentError,
)
from src.services.components.loader_service import ModPluginLoadingError
from src.services.components.upgrade_guide import loader_upgrade_pending


def selected_plugin_loading_method(window: Any) -> str:
    combo = getattr(window, "_equipment_plugin_loading_method_combo", None)
    selected = combo.currentData() if combo is not None else None
    if selected not in {"loader", "native-capture"}:
        selected = window.work_mode_service.deployment_record.get("loading_method")
    return "loader" if selected == "loader" else "native-capture"


def equipment_plugin_loading_method_changed(window: Any, _index: int) -> None:
    method = selected_plugin_loading_method(window)
    try:
        snapshot = window._mod_plugin_loading_service.snapshot()
        if snapshot.phase == "running" and method != "loader":
            combo = window._equipment_plugin_loading_method_combo
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, combo.findData("loader")))
            combo.blockSignals(False)
            QMessageBox.warning(window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.equipment_plugin_loading_method_changed.qmessagebox'), plain_tooltip(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.equipment_plugin_loading_method_changed.qmessagebox_2')))
            return
        record = window.work_mode_service.deployment_record
        record["loading_method"] = method
        window.work_mode_service.update_deployment(record)
        window.work_mode_runtime.invalidate()
        window._refresh_equipment_plugin_status()
        # 重新评估当前方式，避免沿用上一次选择的升级横幅；切换本身不触发部署。
        assess = getattr(window.work_mode_controller, "request_upgrade_assessment", None)
        if assess is not None:
            assess()
    except (EquipmentPluginDeploymentError, ModPluginLoadingError) as error:
        QMessageBox.warning(window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.equipment_plugin_loading_method_changed.qmessagebox'), ui_enum_text(getattr(window, 'text_catalog', None), str(error)))


def activate_equipment_plugin_loading_method(window: Any) -> None:
    if selected_plugin_loading_method(window) == "loader":
        # 系统启动调用可能派发嵌套窗口消息，避免主线程再次进入同一次启动。
        button = window._equipment_plugin_primary_button
        if not button.isEnabled():
            return
        button.setEnabled(False)
        try:
            window._start_equipment_mod_loader()
        finally:
            if isValid(button):
                button.setEnabled(True)
    else:
        window._deploy_equipment_plugin()


def deactivate_equipment_plugin_loading_method(window: Any) -> None:
    window.work_mode_controller.cleanup()


def start_equipment_mod_loader(window: Any) -> None:
    if not window.operation_entry("native_load", "启动 Mod Loader"):
        return
    try:
        window.work_mode_service.require("native_load")
    except PermissionError as error:
        QMessageBox.warning(window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.start_equipment_mod_loader.qmessagebox'), ui_enum_text(getattr(window, 'text_catalog', None), str(error)))
        return
    executable = window.work_mode_service.settings.game_executable
    if not executable.strip():
        window.operation_unavailable("启动 Mod Loader", "尚未选择游戏主程序 HTGame.exe。", target="deployment")
        return
    from src.ui.controllers.native_plugin_deployment_ui import _run_deployment_worker, start_native_loader_from_settings

    workspace = getattr(window._mod_plugin_loading_service, "native_workspace_path", None)
    if workspace is not None:
        policy, context = window.work_mode_service, window.app_context
        root = context.paths.root
        frozen = policy.settings.revision, context.generation

        def current():
            return ((policy.settings.revision, context.generation) == frozen
                    and selected_plugin_loading_method(window) == "loader")

        # 确认放在暂停同步、关闭会话之前。检查期间有嵌套事件循环，返回后重新核对意图。
        pending = _run_deployment_worker(
            window, lambda: loader_upgrade_pending(root, workspace), phase="check",
        )
        if not current():
            return
        if pending:
            catalog = resolve_text_catalog(getattr(window, "text_catalog", None))
            answer = QMessageBox.question(
                window, catalog.render("ui.controllers.start_equipment_mod_loader.qmessagebox"),
                catalog.render("ui.controllers.start_equipment_mod_loader.confirm_upgrade"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes or not current():
                return
    start_native_loader_from_settings(window)


def stop_equipment_mod_loader(window: Any) -> None:
    """停止与清理统一交给模式 owner 的待收尾生命周期。"""
    window.work_mode_controller.cleanup()
