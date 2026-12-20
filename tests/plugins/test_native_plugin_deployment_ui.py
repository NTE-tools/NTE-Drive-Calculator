# 验证新版组件设置入口保留 Loader 选择且不将其送入 D3D 部署。
import os
from types import SimpleNamespace
from threading import Event, get_ident
from unittest.mock import Mock
import pytest
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLabel, QPushButton, QWidget

from src.ui.controllers.native_plugin_deployment_ui import refresh_native_plugin_status
from src.ui.controllers.mod_loader_controller import activate_equipment_plugin_loading_method
from src.services.work_modes.service import WorkModeService
from tests.plugins.test_native_plugin_bundle import make_bundle


def test_settings_deploy_shows_known_reasons_without_exposing_other_errors():
    from src.integrations.components.environment import EquipmentPluginDeploymentError
    from src.integrations.components.native_files import (
        NativeComponentExistingSetUnverified, NativeComponentGameExitRequired,
    )
    from src.ui.controllers.native_plugin_deployment_ui import _deployment_error_hint

    for wait in ('游戏正在运行', '尚未确认游戏已退出'):
        assert _deployment_error_hint(NativeComponentGameExitRequired(wait)) == wait
    assert _deployment_error_hint(NativeComponentExistingSetUnverified('已保留现场文件')) == '已保留现场文件'
    assert 'fixture diagnostic' not in _deployment_error_hint(EquipmentPluginDeploymentError('fixture diagnostic'))


def test_deployment_worker_keeps_gui_event_loop_responsive():
    from src.ui.controllers.native_plugin_deployment_ui import _run_deployment_worker

    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    ready = Event()
    gui_thread = get_ident()
    QTimer.singleShot(20, ready.set)
    try:
        gui_pumped, worker_thread = _run_deployment_worker(parent, lambda: (ready.wait(2), get_ident()))
        assert gui_pumped and worker_thread != gui_thread
    finally:
        parent.close()
        app.processEvents()


@pytest.mark.parametrize('signed_set', [False, True])
@pytest.mark.parametrize('action, accepted', [
    ('取消', False), ('继续部署', True),
])
def test_d3d_confirmation_leads_with_game_exit_and_defaults_to_cancel(monkeypatch, action, accepted, signed_set):
    from src.ui.controllers.native_plugin_deployment_ui import _confirm_d3d_deployment

    app = QApplication.instance() or QApplication([])
    parent = QWidget()

    def inspect(dialog):
        assert dialog.objectName() == 'd3dDeploymentConfirmation'
        assert '完全退出游戏' in dialog.findChild(QLabel, 'd3dDeploymentExitWarning').text()
        assert dialog.findChild(QLabel, 'd3dDeploymentChanges') is None
        # 按真实弹出时的布局核对：完整文字保存在可访问名称，布局后显示文字不得被省略。
        dialog.show()
        app.processEvents()
        buttons = {button.accessibleName() or button.text(): button for button in dialog.findChildren(QPushButton)}
        assert set(buttons) == {'取消', '继续部署'}
        assert all(button.text() == name for name, button in buttons.items())
        assert buttons['取消'].isDefault()
        buttons[action].click()
        return dialog.result()

    monkeypatch.setattr(QDialog, 'exec', inspect)
    try:
        assert _confirm_d3d_deployment(parent, signed_set) is accepted
    finally:
        parent.close()
        app.processEvents()


def test_native_status_preserves_loader_and_routes_only_selected_entry(tmp_path):
    from src.ui.controllers.work_mode_controller import WorkModeController

    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.app_context = SimpleNamespace(paths=SimpleNamespace(root=tmp_path), generation=1)
    window.work_mode_service = WorkModeService(tmp_path / "mode.json")
    combo = window._equipment_plugin_loading_method_combo = QComboBox(window)
    combo.addItem("代理", "proxy")
    combo.addItem("Loader", "loader")
    combo.setCurrentIndex(1)
    window._equipment_plugin_primary_button = QPushButton(window)
    window._equipment_plugin_status_label = QLabel(window)
    threads = []

    def inspect():
        threads.append(get_ident())
        return SimpleNamespace(files_compatible=False, issues=("Loader 运行目录尚未准备组件",))

    service = window._mod_plugin_loading_service = SimpleNamespace(inspect_native_workspace=inspect)
    controller = window.work_mode_controller = WorkModeController(
        window=window, policy=window.work_mode_service, runtime=SimpleNamespace(loader=service))
    loop = QEventLoop(window)
    window._start_equipment_mod_loader = Mock()
    window._deploy_equipment_plugin = Mock()
    try:
        refresh_native_plugin_status(window)
        assert not threads
        controller.loader_checked.connect(loop.quit)
        QTimer.singleShot(2000, loop, loop.quit)
        controller.start()
        loop.exec()
        assert len(threads) == 1 and get_ident() not in threads
        assert "组件未准备好" in window._equipment_plugin_status_label.text()
        assert combo.isEnabled() and combo.currentData() == "loader" and combo.count() == 2
        activate_equipment_plugin_loading_method(window)
        window._start_equipment_mod_loader.assert_called_once()
        window._deploy_equipment_plugin.assert_not_called()
        refresh_native_plugin_status(window)
        combo.setCurrentIndex(combo.findData("native-capture"))
        window._equipment_plugin_status_label.setText("D3D")
        loop.exec()
        activate_equipment_plugin_loading_method(window)
        window._deploy_equipment_plugin.assert_called_once()
        assert len(threads) == 2 and window._equipment_plugin_status_label.text() == "D3D"
    finally:
        controller._observer.close()
        assert controller._observer.wait_closed()
        window.close()
        app.processEvents()


@pytest.fixture
def loader_window(tmp_path, monkeypatch):
    from src.ui.controllers import native_plugin_deployment_ui as native_ui
    from src.ui.controllers.auto_sync_controller import AutoSyncController
    from src.ui.controllers.inventory_sync_controller import _stop_inventory_sync

    app = QApplication.instance() or QApplication([])
    window = QWidget()
    policy = WorkModeService(tmp_path / 'mode.json')
    policy.select_mode('medium', risk_confirmed=True)
    policy.set_game_executable(str(tmp_path / 'HTGame.exe'))
    policy.set_cleanup_pending(False)
    policy.update_deployment({'loading_method': 'loader'})
    window.app_context = SimpleNamespace(paths=SimpleNamespace(root=tmp_path), generation=1)
    window.work_mode_service = policy
    window.work_mode_runtime = SimpleNamespace(start_native_loader=Mock())
    window._mod_plugin_loading_service = SimpleNamespace(native_workspace_path=tmp_path / "loader")
    window._inventory_sync_service = None
    window.invalidate_inventory_sync_notifications = Mock()
    window._stop_inventory_sync = Mock(side_effect=lambda: _stop_inventory_sync(window))
    window.character_profile_sync_controller = SimpleNamespace(request_stop=Mock())
    window.auto_sync_controller = AutoSyncController(window=window, policy=policy, request_check=Mock())
    window.operation_entry = lambda *_args: True
    window.operation_unavailable = Mock()
    window._refresh_equipment_plugin_status = Mock()
    monkeypatch.setattr(native_ui.QMessageBox, 'information', Mock())
    monkeypatch.setattr(native_ui.QMessageBox, 'warning', Mock())
    try:
        yield window
    finally:
        window._inventory_sync_service = None
        window.auto_sync_controller.close()
        window.close()
        window.deleteLater()
        app.processEvents()


def test_native_manual_start_uses_same_mode_owner_and_skips_legacy_workspace(loader_window):
    from src.ui.controllers.mod_loader_controller import start_equipment_mod_loader

    start_equipment_mod_loader(loader_window)
    loader_window.work_mode_runtime.start_native_loader.assert_called_once_with()
    loader_window.operation_unavailable.assert_not_called()


def test_manual_loader_wait_shows_close_launcher_prompt(loader_window):
    from src.ui.controllers import native_plugin_deployment_ui as native_ui
    from src.services.components.loader_service import ModPluginLoadingWaiting

    loader_window.work_mode_runtime.start_native_loader.side_effect = ModPluginLoadingWaiting('官方启动器仍在运行。')
    native_ui.start_native_loader_from_settings(loader_window)
    assert '退出启动器和游戏' in native_ui.QMessageBox.warning.call_args.args[2]
    loader_window.operation_unavailable.assert_not_called()


def test_loader_wait_and_start_leave_ui_responsive(loader_window):
    from src.ui.controllers import native_plugin_deployment_ui as native_ui

    window = loader_window
    gui = get_ident()
    waiting, starting, waited, started = Event(), Event(), Event(), Event()
    timer = QTimer(window)

    def pulse():
        if waiting.is_set():
            waited.set()
        if starting.is_set():
            started.set()

    def stop():
        waiting.set()
        assert waited.wait(2) and get_ident() != gui
        service.is_running = False

    def start():
        assert not service.is_running
        starting.set()
        assert started.wait(2) and get_ident() != gui

    service = SimpleNamespace(is_running=True, request_stop=Mock(), stop=stop)
    window._inventory_sync_service = service
    window.work_mode_runtime.start_native_loader.side_effect = start
    replies = []
    native_ui.QMessageBox.information.side_effect = lambda *_: replies.append(get_ident())
    timer.timeout.connect(pulse)
    timer.start(10)
    try:
        native_ui.start_native_loader_from_settings(window)
    finally:
        timer.stop()
    assert waited.is_set() and started.is_set() and replies == [gui]
    window._stop_inventory_sync.assert_called_once_with()


@pytest.mark.parametrize("timeout", [True, False])
def test_loader_does_not_start_after_stop_timeout_or_account_change(loader_window, timeout):
    from src.ui.controllers import native_plugin_deployment_ui as native_ui

    window = loader_window
    context = window.app_context

    def stop():
        if timeout:
            raise TimeoutError()
        service.is_running = False
        context.generation += 1

    service = SimpleNamespace(is_running=True, request_stop=Mock(), stop=stop)
    window._inventory_sync_service = service
    native_ui.start_native_loader_from_settings(window)
    window.work_mode_runtime.start_native_loader.assert_not_called()
    native_ui.QMessageBox.information.assert_not_called()
    if timeout:
        window.operation_unavailable.assert_called_once()
        window._stop_inventory_sync.assert_not_called()
        assert window._inventory_sync_service is service
    else:
        window.operation_unavailable.assert_not_called()


def test_settings_deploy_routes_minimal_capture_bundle_without_legacy_proxy(tmp_path, monkeypatch):
    from src.ui.controllers import environment_controller as environment
    root, _ = make_bundle(tmp_path)
    policy = WorkModeService(tmp_path / 'mode.json')
    policy.select_mode('medium', risk_confirmed=True)
    policy.set_game_executable(str(tmp_path / 'HTGame.exe'))
    policy.set_cleanup_pending(False)
    window = SimpleNamespace(work_mode_service=policy, operation_entry=lambda *_args: True,
                             app_context=SimpleNamespace(paths=SimpleNamespace(root=root)))
    deploy = Mock()
    monkeypatch.setattr(environment, 'game_process_running', lambda: False)
    monkeypatch.setattr(environment, 'deploy_native_plugin_from_settings', deploy)
    environment._deploy_equipment_plugin(window)
    deploy.assert_called_once_with(window)


@pytest.mark.parametrize('toolkit', [True, False])
def test_manual_shared_reuse_does_not_prompt_or_stop_running_services(tmp_path, monkeypatch, toolkit):
    from src.ui.controllers import native_plugin_deployment_ui as native_ui

    executable = tmp_path / 'HTGame.exe'
    executable.write_bytes(b"fixture")
    roles = {'host': 'd3d12.dll'}
    if toolkit:
        roles['toolkit_profile'] = 'capture-component.json'
    else:
        (tmp_path / native_ui.SHARED_CATALOG_NAME).write_text('inert catalog marker')
    policy = SimpleNamespace(settings=SimpleNamespace(game_executable=str(executable), pending_cleanup=False))
    window = SimpleNamespace(
        app_context=SimpleNamespace(paths=SimpleNamespace(root=tmp_path)),
        native_game_session=SimpleNamespace(battle_active=False, close=Mock()),
        work_mode_service=policy, operation_generation=lambda: (4, 2),
        _mod_plugin_loading_service=SimpleNamespace(snapshot=Mock(return_value=SimpleNamespace(phase='off'))),
    )
    monkeypatch.setattr(native_ui, 'inspect_native_plugin_bundle', lambda _root: SimpleNamespace(
        ready=True, layout=native_ui.SPLIT_PLUGIN_LAYOUT, roles=roles,
    ))
    monkeypatch.setattr(native_ui, 'inspect_deployed_native_plugin', lambda **_kw: SimpleNamespace(runtime_files_compatible=True))
    def no_updates(*_, prefer_packaged_upgrade):
        assert prefer_packaged_upgrade is True
        return False
    monkeypatch.setattr(native_ui, 'shared_proxy_package_changes', no_updates)
    monkeypatch.setattr(native_ui, '_run_deployment_worker', lambda _window, target, **_kw: target())
    confirm = Mock(return_value=False)
    deploy = Mock()
    info = Mock()
    monkeypatch.setattr(native_ui, '_confirm_d3d_deployment', confirm)
    monkeypatch.setattr(native_ui, 'deploy_native_plugin', deploy)
    monkeypatch.setattr(native_ui.QMessageBox, 'information', info)

    native_ui.deploy_native_plugin_from_settings(window)

    info.assert_called_once()
    assert '未重新部署' in info.call_args.args[2]
    confirm.assert_not_called()
    deploy.assert_not_called()
    window.native_game_session.close.assert_not_called()
    if toolkit:
        policy.settings.pending_cleanup = True
        native_ui.deploy_native_plugin_from_settings(window)
        confirm.assert_called_once()
        policy.settings.pending_cleanup = False
        monkeypatch.setattr(native_ui, "shared_proxy_package_changes", lambda *_a, **_kw: True)
        native_ui.deploy_native_plugin_from_settings(window)
        assert confirm.call_count == 2
        deploy.assert_not_called()


def test_loader_button_ignores_nested_start_and_recovers_after_failure():
    app = QApplication.instance() or QApplication([])
    button = QPushButton()
    window = SimpleNamespace(
        _equipment_plugin_primary_button=button,
        _equipment_plugin_loading_method_combo=SimpleNamespace(currentData=lambda: 'loader'),
    )
    calls = []

    def start():
        calls.append(button.isEnabled())
        if len(calls) == 1:
            button.click()
            activate_equipment_plugin_loading_method(window)

    window._start_equipment_mod_loader = start
    button.clicked.connect(lambda: activate_equipment_plugin_loading_method(window))
    try:
        button.click()
        assert calls == [False]
        assert button.isEnabled()
        window._start_equipment_mod_loader = Mock(side_effect=RuntimeError('cancelled'))
        with pytest.raises(RuntimeError, match='cancelled'):
            activate_equipment_plugin_loading_method(window)
        assert button.isEnabled()
        window._start_equipment_mod_loader = start
        button.click()
        assert calls == [False, False]
    finally:
        button.close()
        app.processEvents()


@pytest.mark.parametrize("choice", ["cancel", "accept", "changed", "current"])
def test_loader_upgrade_prompt_precedes_session_stop(loader_window, monkeypatch, choice):
    from src.ui.controllers import mod_loader_controller as control

    window = loader_window
    ui_thread = get_ident()
    checks = []

    def inspect(root, workspace):
        checks.append(get_ident())
        return choice != "current"

    def answer(*args):
        window.character_profile_sync_controller.request_stop.assert_not_called()
        if choice == "changed":
            window.app_context.generation += 1
        buttons = control.QMessageBox.StandardButton
        return buttons.No if choice == "cancel" else buttons.Yes

    question = Mock(side_effect=answer)
    monkeypatch.setattr(control, "loader_upgrade_pending", inspect)
    monkeypatch.setattr(control.QMessageBox, "question", question)
    control.start_equipment_mod_loader(window)
    assert len(checks) == 1 and checks[0] != ui_thread
    assert question.call_count == int(choice != "current")
    expected = int(choice in {"accept", "current"})
    assert window.work_mode_runtime.start_native_loader.call_count == expected
    assert window.character_profile_sync_controller.request_stop.call_count == expected
