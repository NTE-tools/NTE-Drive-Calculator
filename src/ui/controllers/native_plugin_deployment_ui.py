# 在现有设置部署入口展示原生插件配套状态并提交游戏退出后的整套部署。
from pathlib import Path

from src.ui.common.enum_text import ui_enum_text
from src.ui.common.text_catalog import TextActionButton, plain_label, plain_tooltip, resolve_text_catalog
from PySide6.QtCore import QEventLoop, QSize, Qt, QThread, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QMessageBox, QProgressBar, QVBoxLayout

from src.app.theme import theme_color
from src.app.window_geometry import fit_dialog_to_available_screen
from src.integrations.components.game_component_bundle import inspect_game_component_bundle
from src.integrations.components.inspection import inspect_deployed_native_plugin
from src.integrations.components.environment import EquipmentPluginDeploymentError
from src.integrations.components.legacy_game_proxy import legacy_game_proxy_present
from src.integrations.components.native_files import (
    NativeComponentExistingSetUnverified, NativeComponentGameExitRequired,
    PluginDeploymentPendingCleanup, deploy_native_plugin,
)
from src.integrations.components.native_plugin_bundle import SPLIT_PLUGIN_LAYOUT, TOOLKIT_ROLE, inspect_native_plugin_bundle
from src.integrations.components.shared_catalog_discovery import (
    SHARED_CATALOG_NAME, shared_proxy_package_changes,
)
from src.services.components.loader_service import ModPluginLoadingError, ModPluginLoadingWaiting
from src.utils.logger import logger


def _deployment_error_hint(error: Exception) -> str:
    """短提示区分权限、超时与未完成；具体定位保留在检测和日志。"""
    logger.warning(f"组件部署未完成 kind={type(error).__name__}")
    if isinstance(error, (NativeComponentGameExitRequired, NativeComponentExistingSetUnverified)):
        return str(error)
    if isinstance(error, PermissionError):
        return "组件处理未完成；请核对工作模式、游戏目录权限，并确认游戏已退出。"
    if isinstance(error, TimeoutError):
        return "等待组件或同步任务结束超时；请退出游戏后重新检测再试。"
    return "组件处理未完成；请确认游戏和启动器已退出，再到环境设置查看检测详情。"


class _DeploymentWorker(QThread):
    def __init__(self, target, parent):
        super().__init__(parent)
        self._target = target
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self._target()
        except Exception as error:
            self.error = error


class _DeploymentProgress(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.running = True

    def reject(self):
        if not self.running:
            super().reject()

    def closeEvent(self, event):
        if self.running:
            event.ignore()
        else:
            super().closeEvent(event)


def _run_deployment_worker(window, target, *, phase="deploy"):
    """后台执行文件核对与替换，终态后返回原类型错误；期间不取消已派发部署。"""

    dialog = _DeploymentProgress(window)
    catalog = resolve_text_catalog(getattr(window, 'text_catalog', None))
    if phase == "check":
        title = catalog.render('ui.controllers.run_deployment_worker.check_title')
        message = catalog.render('ui.controllers.run_deployment_worker.check_hint')
    elif phase == "loader":
        title = catalog.render('ui.controllers.run_deployment_worker.loader_title')
        message = catalog.render('ui.controllers.run_deployment_worker.loader_hint')
    else:
        title = catalog.render('ui.controllers.run_deployment_worker.dialog')
        message = catalog.render('ui.controllers.run_deployment_worker.label')
    dialog.setWindowTitle(title)
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    layout = QVBoxLayout(dialog)
    label = plain_label(message, dialog)
    label.setWordWrap(True)
    layout.addWidget(label)
    progress = QProgressBar(dialog)
    progress.setRange(0, 0)
    layout.addWidget(progress)
    fit_dialog_to_available_screen(dialog, QSize(420, 120))

    loop = QEventLoop(dialog)
    worker = _DeploymentWorker(target, dialog)
    worker.finished.connect(loop.quit)
    try:
        dialog.show()
        QTimer.singleShot(0, dialog, worker.start)
        loop.exec()
        worker.wait()
        if worker.error is not None:
            raise worker.error
        return worker.result
    finally:
        dialog.running = False
        dialog.close()
        dialog.deleteLater()


def _refresh_work_mode_detection(window) -> None:
    controller = getattr(window, "work_mode_controller", None)
    if controller is not None:
        controller.component_state_changed()


def _set_component_status(label, *, issues=(), ready=False, pending=False, text_catalog=None):
    if pending:
        label.setText(resolve_text_catalog(text_catalog).render('ui.controllers.set_component_status.label'))
        label.setToolTip("")
    elif ready:
        label.setText(resolve_text_catalog(text_catalog).render('ui.controllers.set_component_status.label_2'))
        label.setToolTip("")
    else:
        label.setText(resolve_text_catalog(text_catalog).render('ui.controllers.set_component_status.label_3', value=f'{len(issues)}'))
        label.setToolTip("\n".join(str(issue) for issue in issues))


def apply_loader_status(window, workspace) -> None:
    if window._equipment_plugin_loading_method_combo.currentData() != "loader":
        return
    _set_component_status(window._equipment_plugin_status_label, pending=workspace is None,
                          ready=workspace is not None and workspace.files_compatible,
                          issues=workspace.issues if workspace is not None else (),
                          text_catalog=getattr(window, 'text_catalog', None))


def refresh_native_plugin_status(window) -> None:
    combo = getattr(window, "_equipment_plugin_loading_method_combo", None)
    if combo is not None:
        combo.blockSignals(True)
        index = combo.findData("native-capture")
        if index < 0:
            index = combo.findData("proxy")
            if index >= 0:
                combo.setItemText(index, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.settings.build_environment_card.equipment_plugin_loading_method_combo'))
                combo.setItemData(index, "native-capture")
            else:
                combo.addItem(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.settings.build_environment_card.equipment_plugin_loading_method_combo'), "native-capture")
                index = combo.findData("native-capture")
        if combo.currentData() not in {"loader", "native-capture"}:
            combo.setCurrentIndex(index)
        combo.setEnabled(True)
        combo.blockSignals(False)
    primary = getattr(window, "_equipment_plugin_primary_button", None)
    if primary is not None:
        primary.setText(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.refresh_native_plugin_status.primary') if combo is not None and combo.currentData() == "loader" else resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.refresh_native_plugin_status.primary_2'))
    label = getattr(window, "_equipment_plugin_status_label", None)
    if label is not None:
        if combo is not None and combo.currentData() == "loader":
            # 工作区检查已经包含随包核验，不能在 GUI 线程再读一遍整个发行包。
            label.setText(resolve_text_catalog(getattr(window, 'text_catalog', None)).render(
                'ui.controllers.set_component_status.loader_checking'))
            label.setToolTip("")
            window.work_mode_controller.request_loader_status()
            return
        bundle = inspect_game_component_bundle(window.app_context.paths.root)
        if not bundle.ready:
            _set_component_status(label, issues=bundle.issues, text_catalog=getattr(window, 'text_catalog', None))
        else:
            result = inspect_deployed_native_plugin(
                application_root=window.app_context.paths.root,
                game_executable_path=window.work_mode_service.settings.game_executable,
                deployment_record=window.work_mode_service.deployment_record,
                bundle_inspection=bundle,
                text_catalog=getattr(window, 'text_catalog', None),
            )
            _set_component_status(label, ready=result.runtime_files_compatible, issues=result.issues, text_catalog=getattr(window, 'text_catalog', None))


def _confirm_d3d_deployment(window, signed_set: bool) -> bool:
    dialog = QDialog(window)
    dialog.setObjectName("d3dDeploymentConfirmation")
    dialog.setWindowTitle(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.confirm_d3d_deployment.dialog'))
    dialog.setWindowModality(Qt.WindowModal)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(22, 20, 22, 18)
    layout.setSpacing(14)

    warning = plain_label(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.confirm_d3d_deployment.warning'), dialog)
    warning.setObjectName("d3dDeploymentExitWarning")
    warning.setStyleSheet(f"color:{theme_color('#f85149')};font-size:17px;font-weight:700")
    layout.addWidget(warning)
    guidance = plain_label(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.confirm_d3d_deployment.guidance'), dialog)
    guidance.setWordWrap(True)
    layout.addWidget(guidance)
    detail_key = (
        'ui.controllers.confirm_d3d_deployment.signed_detail'
        if signed_set else 'ui.controllers.confirm_d3d_deployment.detail'
    )
    detail = plain_label(resolve_text_catalog(getattr(window, 'text_catalog', None)).render(detail_key), dialog)
    detail.setObjectName("d3dDeploymentChanges")
    detail.setWordWrap(True)
    detail.setStyleSheet(f"color:{theme_color('#8b949e')}")
    layout.addWidget(detail)

    actions = QHBoxLayout()
    actions.addStretch()
    cancel = TextActionButton(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('common.cancel'), dialog)
    cancel.setDefault(True)
    cancel.setFocus()
    cancel.clicked.connect(dialog.reject)
    actions.addWidget(cancel)
    proceed = TextActionButton(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.confirm_d3d_deployment.proceed'), dialog)
    proceed.setObjectName("d3dDeploymentProceed")
    proceed.setAutoDefault(False)
    proceed.clicked.connect(dialog.accept)
    actions.addWidget(proceed)
    layout.addLayout(actions)
    fit_dialog_to_available_screen(dialog, QSize(560, 250))
    return dialog.exec() == QDialog.Accepted


def deploy_native_plugin_from_settings(window) -> None:
    policy = window.work_mode_service
    context = window.app_context
    session = window.native_game_session
    root = context.paths.root
    loader = window._mod_plugin_loading_service
    executable = policy.settings.game_executable
    generation = window.operation_generation()
    pending = policy.settings.pending_cleanup

    def preflight():
        bundle = inspect_native_plugin_bundle(root)
        if not bundle.ready:
            return bundle, False, False
        running = loader.snapshot(bundle_inspection=bundle).phase == "running"
        if running or pending or not executable or bundle.layout != SPLIT_PLUGIN_LAYOUT:
            return bundle, running, False
        directory = Path(executable).parent
        # 四件版不依赖旧旁签；已核对且显式升级也无需写入时才允许无副作用复用。
        if TOOLKIT_ROLE not in bundle.roles and not (directory / SHARED_CATALOG_NAME).is_file():
            return bundle, False, False
        observed = inspect_deployed_native_plugin(
            application_root=root, game_executable_path=executable, bundle_inspection=bundle,
        )
        reuse = (observed.runtime_files_compatible and not legacy_game_proxy_present(directory)
                 and not shared_proxy_package_changes(root, bundle, directory, prefer_packaged_upgrade=True))
        return bundle, False, reuse

    try:
        bundle, running, reuse = _run_deployment_worker(window, preflight, phase="check")
    except (EquipmentPluginDeploymentError, ModPluginLoadingError, OSError) as error:
        window.operation_unavailable("部署原生组件", _deployment_error_hint(error), target="deployment")
        return
    if (window.operation_generation() != generation or policy.settings.game_executable != executable
            or policy.settings.pending_cleanup != pending):
        return
    if not bundle.ready:
        window.operation_unavailable("部署原生组件", "；".join(bundle.issues), target="deployment")
        return
    if session.battle_active:
        QMessageBox.information(window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.refresh_native_plugin_status.primary_2'), plain_tooltip(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.deploy_native_plugin_from_settings.qmessagebox')))
        return
    if running:
        QMessageBox.information(window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.refresh_native_plugin_status.primary_2'), plain_tooltip(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.deploy_native_plugin_from_settings.qmessagebox_4')))
        return
    if reuse:
        text = resolve_text_catalog(getattr(window, 'text_catalog', None))
        QMessageBox.information(
            window, text.render('ui.controllers.refresh_native_plugin_status.primary_2'),
            plain_tooltip(text.render('ui.controllers.deploy_native_plugin_from_settings.reuse')),
        )
        return
    if not _confirm_d3d_deployment(window, bundle.layout == SPLIT_PLUGIN_LAYOUT):
        return

    runtime = window.work_mode_runtime

    def guard(capability):
        policy.require(capability)
        if ((policy.operation_revision, context.generation) != generation
                or policy.settings.game_executable != executable
                or session.battle_active):
            raise PermissionError("原生组件部署上下文已改变，已停止操作。")

    try:
        guard("native_load")
        invalidate = getattr(window, "invalidate_inventory_sync_notifications", None)
        if invalidate is not None:
            invalidate()
        sync_service = getattr(window, "_inventory_sync_service", None)
        if sync_service is not None:
            sync_service.request_stop()
        window.character_profile_sync_controller.request_stop()

        def deploy_after_stop():
            nonlocal generation
            if sync_service is not None and sync_service.is_running:
                sync_service.stop()
            session.close()
            revision = runtime.prepare_manual_native_deployment(expected_operation_revision=generation[0])
            generation = (revision, generation[1])
            guard("native_load")
            return deploy_native_plugin(
                application_root=root,
                game_executable_path=executable,
                operation_guard=guard,
                cleanup_legacy_proxy=True,
                deployment_record=policy.deployment_record,
                prefer_packaged_upgrade=True,
            )

        try:
            deployed = _run_deployment_worker(window, deploy_after_stop)
        finally:
            if sync_service is None or not sync_service.is_running:
                window._stop_inventory_sync()
        runtime.save_deployment(deployed)
        window._refresh_equipment_plugin_status()
        _refresh_work_mode_detection(window)
        QMessageBox.information(window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.deploy_native_plugin_from_settings.qmessagebox_2'), plain_tooltip(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.deploy_native_plugin_from_settings.qmessagebox_3')))
    except PluginDeploymentPendingCleanup as error:
        runtime.save_pending_deployment(error)
        _refresh_work_mode_detection(window)
        QMessageBox.warning(
            window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.deploy_native_plugin_from_settings.qmessagebox_5'),
            plain_tooltip(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.deploy_native_plugin_from_settings.qmessagebox_6')),
        )
    except (EquipmentPluginDeploymentError, PermissionError, TimeoutError) as error:
        if window.work_mode_service.allowed("native_load"):
            window.operation_unavailable("部署原生组件", _deployment_error_hint(error), target="deployment")


def start_native_loader_from_settings(window) -> None:
    policy, context = window.work_mode_service, window.app_context
    runtime = window.work_mode_runtime
    generation = policy.operation_revision, context.generation

    def current():
        return (policy.operation_revision, context.generation) == generation

    try:
        with window.auto_sync_controller.suspend_for_loader() as service:
            window.character_profile_sync_controller.request_stop()

            def start_after_stop():
                if service is not None and service.is_running:
                    service.stop()
                # 等待结束后再核对原操作代次；工作线程只访问服务，不访问窗口。
                if current():
                    runtime.start_native_loader()

            _run_deployment_worker(window, start_after_stop, phase="loader")
        if not current():
            return
        window._refresh_equipment_plugin_status()
        _refresh_work_mode_detection(window)
        QMessageBox.information(window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.start_native_loader_from_settings.qmessagebox'),
                                plain_tooltip(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.start_native_loader_from_settings.qmessagebox_2')))
    except ModPluginLoadingWaiting as error:
        if not current():
            return
        window._refresh_equipment_plugin_status()
        QMessageBox.warning(
            window, resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.start_native_loader_from_settings.qmessagebox_3'),
            plain_tooltip(resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.start_native_loader_from_settings.qmessagebox_4') + ui_enum_text(getattr(window, 'text_catalog', None), str(error)) +
            resolve_text_catalog(getattr(window, 'text_catalog', None)).render('ui.controllers.start_native_loader_from_settings.qmessagebox_5')),
        )
    except (EquipmentPluginDeploymentError, ModPluginLoadingError, PermissionError, TimeoutError) as error:
        if not current():
            return
        window._refresh_equipment_plugin_status()
        window.operation_unavailable("启动原生 Loader", _deployment_error_hint(error), target="deployment")
