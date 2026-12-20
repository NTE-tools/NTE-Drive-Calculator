# 验证旧版组件清理结果能继续引导，等待与故障不越级。
from __future__ import annotations

from src.domain.preferences.work_mode import WorkMode
from src.services.components.upgrade_guide import UpgradeEvidence
from tests.work_modes.test_controller import controller, qt_app  # noqa: F401 - 复用同一离屏控制器契约夹具。


def test_offline_and_low_risk_modes_skip_upgrade_guide_detection(controller, monkeypatch):
    c, _window, policy, _events, _popups, _probe = controller
    called = []
    monkeypatch.setattr(
        "src.ui.controllers.component_upgrade_guide.inspect_upgrade_evidence",
        lambda **_kwargs: called.append(True),
    )
    for mode in (WorkMode.OFFLINE, WorkMode.LOW):
        policy.select_mode(mode, risk_confirmed=mode != WorkMode.OFFLINE)
        c._upgrade_evidence = UpgradeEvidence("update", "stale", "", "native-capture")
        c._observer.jobs.clear()
        c.start_upgrade_guidance()
        c._observer.run_jobs()
        assert called == []
        assert c._upgrade_evidence is None
        assert c._upgrade_stage() is None


def test_hd_move_offers_deployment_without_redirecting_cleanup(controller):
    c, _window, policy, _events, _popups, _probe = controller
    policy.select_mode(WorkMode.MEDIUM, risk_confirmed=True)
    c._upgrade_evidence = UpgradeEvidence("relocated", "", "", "native-capture")
    assert c._upgrade_evidence.requires_attention
    assert c._upgrade_stage() == "deploy"


def test_signed_version_update_goes_directly_to_existing_deploy_step(controller):
    c, _window, policy, _events, _popups, _probe = controller
    policy.select_mode(WorkMode.MEDIUM, risk_confirmed=True)
    c._upgrade_flow_active = False
    c._upgrade_evidence = UpgradeEvidence("signed_version_update", "", "", "native-capture")
    assert c._upgrade_stage() == "deploy"


def test_upgrade_cleanup_continues_to_mode_step_after_result(controller, qt_app):
    c, _window, policy, _events, _popups, _probe = controller
    policy.select_mode(WorkMode.MEDIUM, risk_confirmed=True)
    c._upgrade_flow_active = True
    c._upgrade_cleanup_resume = True
    c._upgrade_evidence = UpgradeEvidence("legacy", "旧组件待清理。", "", "native-capture")
    opened = []
    c._show_upgrade_when_idle = lambda: opened.append(c._upgrade_stage())

    def clean(**_kwargs):
        c.runtime.cleanup_detail = "旧组件已清理。"
        policy.set_cleanup_pending(False)

    c.runtime.cleanup = clean
    c.cleanup()
    c._observer.run_jobs()
    assert c._cleanup_dialog is not None
    assert c._cleanup_dialog.continue_button.isVisible()
    c._cleanup_dialog.continue_button.click()
    qt_app.processEvents()
    assert opened == ["mode"]
    assert c._cleanup_dialog is None


def test_upgrade_cleanup_waiting_does_not_advance(controller, qt_app):
    c, _window, _policy, _events, _popups, _probe = controller
    c._upgrade_flow_active = True
    c._upgrade_cleanup_resume = True
    c.runtime.cleanup = lambda **_kwargs: setattr(c.runtime, "cleanup_detail", "请先退出游戏。")
    c.cleanup()
    c._observer.run_jobs()
    assert not c._cleanup_dialog.continue_button.isVisible()
    c._cleanup_dialog.reject()
    qt_app.processEvents()
    assert not c._upgrade_cleanup_resume


def test_closing_success_result_does_not_force_reopen(controller, qt_app):
    c, _window, policy, _events, _popups, _probe = controller
    c._upgrade_flow_active = True
    c._upgrade_cleanup_resume = True
    opened = []
    c._show_upgrade_when_idle = lambda: opened.append(True)

    def clean(**_kwargs):
        c.runtime.cleanup_detail = "旧组件已清理。"
        policy.set_cleanup_pending(False)

    c.runtime.cleanup = clean
    c.cleanup()
    c._observer.run_jobs()
    c._cleanup_dialog.reject()
    qt_app.processEvents()
    assert opened == []
    assert not c._upgrade_cleanup_resume


def test_deferred_loader_upgrade_preserves_active_cleanup(controller):
    c, _window, policy, *_ = controller
    policy.select_mode(WorkMode.MEDIUM, risk_confirmed=True)
    c._upgrade_evidence = UpgradeEvidence("deferred_loader_update", "", "", "loader")
    c._upgrade_flow_active = False
    assert c._upgrade_stage() is None
    c._upgrade_flow_active = True
    policy.set_cleanup_pending(True)
    assert c._upgrade_stage() == "cleanup"


def test_dps_managed_stage_opens_settings_and_never_loops_cleanup(controller, qt_app):
    from src.features.settings.component_upgrade_dialog import ComponentUpgradeDialog

    c, window, policy, _events, _popups, _probe = controller
    policy.select_mode(WorkMode.MEDIUM, risk_confirmed=True)
    c._upgrade_flow_active = False
    c._upgrade_evidence = UpgradeEvidence("dps_managed", "DPS 回执不匹配。", "请通过 DPS 更新或改用 Loader。", "native-capture")
    assert c._upgrade_stage() == "dps_managed"
    opened = []
    c.open_settings = lambda section: opened.append(section)
    dialog = ComponentUpgradeDialog(
        window, stage="dps_managed",
        method="native-capture", on_action=c._upgrade_action,
    )
    try:
        assert "DPS" in dialog.title.text()
        assert dialog.action.text() == "前往环境设置"
        dialog.action.click()
        qt_app.processEvents()
    finally:
        dialog.close()
        dialog.deleteLater()
        qt_app.processEvents()
    assert opened == ["loading_method"]
    policy.select_mode(WorkMode.LOW, risk_confirmed=True)
    policy.set_cleanup_pending(False)
    assert c._upgrade_stage() is None


def test_cleanup_skipping_dps_advances_to_dps_managed_instead_of_looping(controller, qt_app):
    c, _window, policy, _events, _popups, _probe = controller
    policy.select_mode(WorkMode.MEDIUM, risk_confirmed=True)
    c._upgrade_flow_active = True
    c._upgrade_cleanup_resume = True
    c._upgrade_evidence = UpgradeEvidence("legacy", "旧组件待清理。", "", "native-capture")
    opened = []
    c._show_upgrade_when_idle = lambda: opened.append(c._upgrade_stage())

    def clean(**_kwargs):
        c.runtime.cleanup_detail = "已跳过 DPS 管理的游戏目录组件，未删除共享文件或回执。"
        policy.set_cleanup_pending(False)

    c.runtime.cleanup = clean
    from src.ui.controllers.component_upgrade_guide import UpgradeResult
    c.request_upgrade_assessment = lambda **_kwargs: c._apply(
        UpgradeResult(
            policy.settings.revision, c.window.app_context.generation,
            UpgradeEvidence("dps_managed", "DPS 回执不匹配。", "请在 DPS 更新。", "native-capture"),
            False,
        )
    )
    c.cleanup()
    c._observer.run_jobs()
    assert c._cleanup_dialog is not None
    assert c._cleanup_dialog.continue_button.isVisible()
    c._cleanup_dialog.continue_button.click()
    qt_app.processEvents()
    assert opened == ["dps_managed"]


def test_cleanup_still_requiring_cleanup_hides_continue_button_to_prevent_loop(controller, qt_app):
    from src.ui.controllers.component_upgrade_guide import UpgradeResult

    c, _window, policy, _events, _popups, _probe = controller
    policy.select_mode(WorkMode.MEDIUM, risk_confirmed=True)
    c._upgrade_flow_active = True
    c._upgrade_cleanup_resume = True
    c._upgrade_evidence = UpgradeEvidence("update", "旧组件未匹配。", "", "native-capture")

    def clean(**_kwargs):
        c.runtime.cleanup_detail = "已跳过无法移除的文件。"
        policy.set_cleanup_pending(False)

    c.runtime.cleanup = clean
    c.request_upgrade_assessment = lambda **_kwargs: c._apply(
        UpgradeResult(
            policy.settings.revision, c.window.app_context.generation,
            UpgradeEvidence("update", "旧组件仍未匹配。", "", "native-capture"),
            False,
        )
    )
    c.cleanup()
    c._observer.run_jobs()
    assert c._cleanup_dialog is not None
    assert not c._cleanup_dialog.continue_button.isVisible()
    assert not c._upgrade_cleanup_resume
    c._cleanup_dialog.reject()
    qt_app.processEvents()


def test_upgrade_dialog_stages_and_method_copy(controller, qt_app):
    from src.features.settings.component_upgrade_dialog import ComponentUpgradeDialog

    _c, window, _policy, _events, _popups, _probe = controller
    actions = []
    dialog = ComponentUpgradeDialog(
        window, stage="cleanup", method="native-capture",
        on_action=actions.append,
    )
    try:
        assert dialog.steps.isVisibleTo(dialog)
        assert dialog.cancel.isVisibleTo(dialog)
        assert "启动器" not in dialog.next_step.text()
        assert not hasattr(dialog, "technical_toggle")

        dialog.show_stage("cleanup", method="loader")
        assert "启动器" in dialog.next_step.text()

        dialog.show_stage("dps_managed", method="native-capture")
        assert not dialog.steps.isVisibleTo(dialog)
        assert "DPS" in dialog.badge.text()

        dialog.show_stage("deploy", method="native-capture")
        assert "D3D" in dialog.next_step.text()
        dialog.show_stage("deploy", method="loader")
        assert "Loader" in dialog.next_step.text()

        dialog.show_stage("done", method="native-capture")
        assert not dialog.cancel.isVisibleTo(dialog)
        dialog.action.click()
        qt_app.processEvents()
        assert actions == ["done"]
    finally:
        dialog.close()
        dialog.deleteLater()
        qt_app.processEvents()
