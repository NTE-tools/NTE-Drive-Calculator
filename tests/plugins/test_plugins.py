# 验证插件偏好、风险模式和共享原生会话的独立生命周期。
import json
from types import SimpleNamespace

import pytest

from src.domain.preferences.plugin_settings import PluginSettings
from src.integrations.preferences.plugin_settings_store import PluginSettingsStore
from src.services.plugins.hud import PluginService
from src.services.native_session.session import NativeGameSession
from tests.native_session.test_native_game_session import FakeNativeCore
from tests.support.qt_cleanup import dispose_windows_created_by_test as dispose_windows_created_by_test


class Policy:
    def __init__(self):
        self.enabled = True
        self.settings = SimpleNamespace(paused=False)

    def allowed(self, _, *, automatic=False):
        return self.enabled


def make_service(tmp_path, probe_dps=None):
    policy = Policy()
    core = FakeNativeCore()
    core.hello_result["capabilities"].append("native_hud_v1")
    session = NativeGameSession(factory=lambda: core, guard=lambda _: None)
    service = PluginService(probe_dps=probe_dps, store=PluginSettingsStore(tmp_path / "plugins.json"), policy=policy, session=session)
    return service, session, core, policy


def test_dps_first_does_not_claim_hud_on_sync_connection(tmp_path):
    states = iter((True, None, False))
    service, session, core, _ = make_service(tmp_path, lambda: next(states))
    session.inspect()
    before = list(core.calls)
    service.update(cooldown=True)
    service.apply_current()
    assert service.status == "DPS 运行中，插件已暂停"
    service.observe(SimpleNamespace(game_running=True))
    assert service.status == "等待检测 DPS 状态"
    assert core.calls == before and not core.closed
    service.observe(SimpleNamespace(game_running=True))
    assert core.calls[-1] == ("native.hud.configure", service.settings.payload())
    session.close()


def test_dps_pauses_once_preserving_battle_and_latest_preferences(tmp_path):
    states = iter((False, True, True, False))
    service, session, core, _ = make_service(tmp_path, lambda: next(states))
    service.update(cooldown=True, enemy_bars=True)
    probe = SimpleNamespace(game_running=True)
    service.observe(probe)
    lease = session.battle_client()
    before = len(core.calls)
    service.observe(probe)
    assert service.status == "DPS 运行中，插件已暂停"
    assert service.settings.cooldown and service.settings.enemy_bars
    service.update(enemy_bars=False)
    service.apply_current()
    assert core.calls[before:] == [("native.hud.configure", PluginSettings().payload())]
    assert session.battle_active and not core.closed
    service.observe(probe)
    assert core.calls[-1][1]["cooldown"] and not core.calls[-1][1]["enemy_bars"]
    lease.close()
    session.close()


def test_pause_revokes_hud_without_reconnecting_or_stopping_battle(tmp_path):
    running = [False]
    service, session, core, _ = make_service(tmp_path, lambda: running[0])
    core.hello_result["capabilities"].append("native_plugins_pause_v1")
    call = core.call

    def reply(method, params=None, **kwargs):
        result = call(method, params, **kwargs)
        return dict(params) if method == "native.plugins.pause" else result

    core.call = reply
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    lease = session.battle_client()
    before = len(core.calls)
    running[0] = True
    service.apply_current()
    service.apply_current()
    assert core.calls[before:] == [("native.plugins.pause", {"paused": True})]
    assert not core.closed and session.battle_active
    running[0] = False
    service.apply_current()
    assert core.calls[before+1:] == [("native.plugins.pause", {"paused": False}),
                                    ("native.hud.configure", service.settings.payload())]
    assert service.status == "运行中" and session.battle_active and not core.closed
    lease.close()
    session.close()


def test_wheel_stopped_before_pause_keeps_auto_sync_lease(tmp_path):
    running = [False]
    service, session, core, _ = make_service(tmp_path, lambda: running[0])
    core.hello_result["capabilities"].extend(["native_inventory_dto_v1", "native_plugins_pause_v1"])
    lease = session.inventory_client(automatic=True)
    call = core.call

    def reply(method, params=None, **kwargs):
        result = call(method, params, **kwargs)
        return dict(params) if method == "native.plugins.pause" else result

    core.call = reply
    session._quick_wheel_client = core
    session._quick_wheel_active = False
    before = len(core.calls)
    try:
        for running[0] in (True, True, False):
            service.apply_current()
            assert lease.start() is lease and not core.closed
        assert core.calls[before:] == [("native.plugins.pause", {"paused": True}),
                                       ("native.plugins.pause", {"paused": False})]
    finally:
        lease.close()
        session.close()


def test_pause_unknown_receipt_never_replays_or_enables(tmp_path):
    running = [False]
    service, session, core, _ = make_service(tmp_path, lambda: running[0])
    core.hello_result["capabilities"].append("native_plugins_pause_v1")
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    before = len(core.calls)
    running[0] = True
    service.apply_current()
    assert "未确认" in service.status
    running[0] = False
    service.apply_current()
    service.apply_current()
    assert core.calls[before:] == [("native.plugins.pause", {"paused": True}),
                                   ("native.plugins.pause", {"paused": False})]
    assert "未确认" in service.status and not core.closed
    session.close()


def test_dps_pause_unconfirmed_does_not_repeat_unknown_stop(tmp_path):
    states = iter((False, True, True))
    service, session, core, _ = make_service(tmp_path, lambda: next(states))
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    core.on_call = lambda *_: (_ for _ in ()).throw(RuntimeError("busy"))
    service.apply_current()
    assert "未确认" in service.status
    before = len(core.calls)
    service.apply_current()
    assert len(core.calls) == before and "未确认" in service.status
    core.on_call = None
    session.close()


def test_dps_probe_exact_desktop_name_and_unknown(monkeypatch):
    from src.integrations.game_runtime import native_capture_process as processes

    def find(name):
        assert name == "nte-dps-tool.exe"
        return [1, 2]

    monkeypatch.setattr(processes, "_matching_pids", find)
    assert processes.dps_running() is True

    def failed(name):
        raise OSError()

    monkeypatch.setattr(processes, "_matching_pids", failed)
    assert processes.dps_running() is None


def test_defaults_do_not_start_native_client(tmp_path):
    service, _, core, _ = make_service(tmp_path)
    service.observe(SimpleNamespace(game_running=True))
    assert not core.is_running
    assert not core.calls


def test_both_plugins_and_auto_sync_off_release_existing_idle_connection(tmp_path):
    service, session, core, policy = make_service(tmp_path)
    session.inspect()
    policy.allowed = lambda _, automatic=False: not automatic
    service.observe(SimpleNamespace(game_running=True))
    assert core.closed
    assert not core.is_running


def test_direct_plugin_change_uses_existing_session_without_starting_capture(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    service.update(cooldown=True, enemy_bars=True)
    service.apply_current()
    assert not core.is_running  # No second connection or automatic load for a switch.
    service.observe(SimpleNamespace(game_running=True))
    lease = session.battle_client()
    before = len(core.calls)
    service.update(cooldown=False)
    assert service.status_for("cooldown") == "关闭显示待确认"
    service.apply_current()
    assert core.calls[before:] == [("native.hud.configure", service.settings.payload())]
    assert not core.calls[-1][1]["cooldown"] and core.calls[-1][1]["enemy_bars"]
    assert session.battle_active and not core.closed
    lease.close()
    session.close()


def test_failed_hud_disable_is_not_reported_as_closed(tmp_path):
    from src.features.plugins.page import PluginsPage
    service, session, core, _ = make_service(tmp_path)
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    core.on_call = lambda *_: (_ for _ in ()).throw(RuntimeError("busy"))
    service.update(cooldown=False)
    service.apply_current()
    assert PluginsPage._status_presentation(service.status_for("cooldown"), False) == (
        "关闭待确认", "warning")
    core.on_call = None
    service.apply_current()
    assert PluginsPage._status_presentation(service.status_for("cooldown"), False)[0] == "已关闭"
    session.close()


@pytest.mark.parametrize(("key", "enabled", "bad", "good", "other"), [
    ("cooldown", False, 27, 26, "enemy_bars"),
    ("cooldown", True, 26, 27, "enemy_bars"),
    ("enemy_bars", False, 27, 25, "cooldown"),
    ("enemy_bars", True, 25, 27, "cooldown"),
    ("enemy_bars", True, 19, 27, "cooldown"),  # HP 位没有按设置生效
])
def test_hud_checks_each_receipt_and_rechecks_mismatched_options(tmp_path, key, enabled, bad, good, other):
    from src.features.plugins.page import PluginsPage
    service, session, core, _ = make_service(tmp_path)
    call = core.call

    def reply(method, params=None, **kwargs):
        result = call(method, params, **kwargs)
        return {**result, "options": mask} if method == "native.hud.configure" else result

    core.call = reply
    mask = bad
    service.update(**{key: enabled, other: True})
    service.observe(SimpleNamespace(game_running=True))
    assert PluginsPage._status_presentation(service.status_for(key), enabled) == ("显示未确认", "warning")
    assert service.status_for(other) == "运行中"

    mask = good
    service.apply_current()
    assert service.status_for(key) == ("运行中" if enabled else "未启用")
    assert [method for method, _ in core.calls].count("native.hud.configure") == 2
    session.close()


def test_hud_dps_priority_preserves_calc_switches_and_refreshes_ownership(tmp_path):
    from src.features.plugins.page import PluginsPage
    service, session, core, _ = make_service(tmp_path)
    original = core.call
    controller = "dps"

    def reply(method, params=None, **kwargs):
        result = original(method, params, **kwargs)
        if method != "native.hud.configure":
            return result
        # DPS can explicitly close both displays while Calc wants cooldown.
        return {**result, "controller": controller, "options": 0 if controller == "dps" else 25}

    core.call = reply
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    assert service.store.load().cooldown is True
    assert service.store.load().enemy_bars is False
    for name, checked in (("cooldown", True), ("enemy_bars", False)):
        assert PluginsPage._status_presentation(service.status_for(name), checked) == ("由 DPS Toolkit 控制", "warning")

    controller = "calc"
    service.apply_current()
    assert service.status_for("cooldown") == "运行中"
    assert service.status_for("enemy_bars") == "未启用"
    controller = "dps"
    service.apply_current()
    assert service.status_for("cooldown") == "由 DPS Toolkit 控制"
    session.close()


def test_global_preferences_and_independent_switches(tmp_path):
    service, _, _, _ = make_service(tmp_path)
    service.update(cooldown=True, enemy_bars=True, hp=False)
    service.update(cooldown=False)
    saved = service.store.load()
    assert saved == PluginSettings(cooldown=False, enemy_bars=True, hp=False)
    service.observe(SimpleNamespace(game_running=False))
    assert service.status == "等待游戏"


def test_plugin_apply_status_only_changes_the_affected_card(tmp_path):
    service, _, _, _ = make_service(tmp_path)
    service.update(cooldown=True, enemy_bars=True)
    service.observe(SimpleNamespace(game_running=False))
    assert service.status_for("cooldown") == "等待游戏"
    assert service.status_for("enemy_bars") == "等待游戏"
    service.update(hp=False)
    assert service.status_for("cooldown") == "等待游戏"
    assert service.status_for("enemy_bars") == "设置已保存，等待应用"
    assert service.store.load().hp is False  # 单卡状态与已保存偏好分开验证。


def test_low_mode_disables_live_hud_and_persists_switches_without_losing_options(tmp_path):
    service, _, core, policy = make_service(tmp_path)
    service.update(cooldown=True, enemy_bars=True, hp=False)
    service.observe(SimpleNamespace(game_running=True))
    assert core.calls[-1][1]["cooldown"]
    policy.enabled = False
    service.observe(SimpleNamespace(game_running=True))
    assert not core.calls[-1][1]["cooldown"]
    assert service.settings == PluginSettings(hp=False)
    assert service.store.load() == service.settings
    with pytest.raises(PermissionError):
        service.update(enemy_bars=True)
    policy.enabled = True
    service.observe(SimpleNamespace(game_running=True))
    assert not core.calls[-1][1]["cooldown"]
    assert not core.calls[-1][1]["enemy_bars"]


def test_pause_does_not_clear_saved_plugin_switches(tmp_path):
    service, _, core, policy = make_service(tmp_path)
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    policy.settings.paused = True
    service.observe(SimpleNamespace(game_running=True))
    assert not core.calls[-1][1]["cooldown"]
    assert service.store.load().cooldown


@pytest.mark.parametrize('mode', ['offline', 'low'])
def test_downgrade_disables_even_enemy_bars_with_no_selected_content(tmp_path, mode):
    from src.services.work_modes.service import WorkModeService
    service, _, core, _ = make_service(tmp_path)
    policy = WorkModeService(tmp_path / 'mode.json')
    policy.select_mode('medium', risk_confirmed=True)
    service.policy = policy
    # 老配置可能保存空内容的开启状态；新请求不再产生这种组合。
    service.store.save(PluginSettings(enemy_bars=True, hp=False, unbalance=False))
    service.settings = service.store.load()
    policy.select_mode(mode, risk_confirmed=mode == 'low')
    service.apply_mode_policy()
    assert service.store.load() == PluginSettings(hp=False, unbalance=False)
    assert not core.calls


@pytest.mark.parametrize('mode', ['offline', 'low', 'medium', 'developer'])
def test_plugins_page_is_viewable_in_every_mode(tmp_path, monkeypatch, mode):
    from unittest.mock import Mock
    from src.services.work_modes.service import WorkModeService
    from src.ui.common import operation_guidance
    from src.ui.main_window.main_window_navigation_mixin import MainWindowNavigationMixin
    from src.ui.main_window.navigation import nav_index_map
    policy = WorkModeService(tmp_path / 'mode.json')
    policy.select_mode(mode, risk_confirmed=mode != 'offline')
    prompts = []
    monkeypatch.setattr(operation_guidance, 'prompt_operation_settings',
                        lambda *args, **kwargs: prompts.append(kwargs))
    window = SimpleNamespace(
        stack=SimpleNamespace(currentIndex=lambda: 0, setCurrentIndex=Mock()),
        _nav_key_for_index=lambda _: 'home', topbar_title=Mock(), topbar_team_notice=Mock(), topbar_catalog_return=Mock(),
        topbar_source_label=Mock(), topbar_equipment_modes=Mock(), _nav_buttons={},
        _refresh_navigation_item=Mock(),
    )
    window.operation_entry = lambda cap, feature: operation_guidance.allow_operation_entry(
        None, policy, cap, feature, lambda _: None)
    MainWindowNavigationMixin._go(window, 'plugins')
    assert not prompts
    window.stack.setCurrentIndex.assert_called_once_with(nav_index_map()['plugins'])


def test_display_changes_reuse_capture_client_without_start_or_stop(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    service.update(enemy_bars=True)
    service.observe(SimpleNamespace(game_running=True))
    assert all(method == "native.hud.configure" for method, _ in core.calls)
    session.close()
    disabled = [params for method, params in core.calls if method == "native.hud.configure"][-1]
    assert not any(disabled.values())
    assert core.closed


def test_unsupported_components_show_update_reason(tmp_path):
    service, _, core, _ = make_service(tmp_path)
    core.hello_result["capabilities"].remove("native_hud_v1")
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    assert "更新配套" in service.status
    assert not core.calls


def test_plugin_cards_remain_editable_across_modes_and_themes(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from src.app.theme import apply_app_theme
    from src.features.plugins.page import PluginsPage
    app = QApplication.instance() or QApplication([])
    service, _, _, policy = make_service(tmp_path)
    applied = []
    routes = []
    page = PluginsPage(
        service=service, request_apply=lambda: applied.append(True),
        show_detection=lambda: routes.append("detection"),
    )
    page.resize(820, 540)
    for theme in ("black",):
        apply_app_theme(app, theme)
        page.show()
        app.processEvents()
        assert page.cards["cooldown"][0].isEnabled()
    page.cards["cooldown"][0].click()
    assert service.settings.cooldown and applied
    policy.enabled = False
    page.refresh()
    assert page.cards["cooldown"][0].isEnabled()  # Can still turn the saved selection off.
    assert not page.cards["enemy_bars"][0].isEnabled()
    page.environment_button.click()
    assert page.environment_button.text() == "检测详情"
    assert routes == ["detection"]
    page.close()


def test_plugin_page_uses_inline_options_and_clear_status_labels(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QCheckBox
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton
    from src.features.plugins.page import PluginsPage
    QApplication.instance() or QApplication([])
    service, _, _, _ = make_service(tmp_path)
    service.update(cooldown=True, enemy_bars=True)
    service.observe(SimpleNamespace(game_running=False))
    applied = []
    page = PluginsPage(
        service=service, request_apply=lambda: applied.append(True),
        show_detection=lambda: None,
    )
    labels = {label.text() for label in page.findChildren(QLabel)}
    buttons = {button.text() for button in page.findChildren(QPushButton)}
    assert {"技能冷却", "敌人状态", "等待启动游戏"} <= labels
    assert {"刷新状态", "检测详情"} <= buttons
    assert "设置" not in buttons
    assert not any("就绪" in box.text() for box in page.findChildren(QCheckBox))
    page.option_boxes["enemy_bars"]["hp"].click()
    assert not service.settings.hp and applied
    assert page.cards["cooldown"][1].text() == "等待启动游戏"
    assert page.cards["enemy_bars"][1].text() == "正在应用"
    page.close()


def test_refresh_button_reports_progress_until_observation_arrives(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from src.features.plugins.page import PluginsPage
    QApplication.instance() or QApplication([])
    service, _, _, _ = make_service(tmp_path)
    requested = []
    page = PluginsPage(
        service=service, request_apply=lambda: requested.append(True),
        show_detection=lambda: None,
    )
    page.refresh_button.click()
    assert requested == [True]
    assert page.refresh_button.text() == "正在刷新…"
    assert not page.refresh_button.isEnabled()
    page.refresh(SimpleNamespace())
    assert page.refresh_button.text() == "刷新状态"
    assert page.refresh_button.isEnabled()
    page.close()


def test_enemy_display_never_stays_enabled_without_content(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from src.features.plugins.page import PluginsPage
    QApplication.instance() or QApplication([])
    service, _, _, _ = make_service(tmp_path)
    service.update(hp=False, unbalance=False)
    page = PluginsPage(
        service=service, request_apply=lambda: None,
        show_detection=lambda: None,
    )
    page.cards["enemy_bars"][0].click()
    assert not service.settings.enemy_bars and not service.settings.hp and not service.settings.unbalance
    page.option_boxes["enemy_bars"]["hp"].click()
    page.cards["enemy_bars"][0].click()
    assert service.settings.enemy_bars and service.settings.hp and not service.settings.unbalance
    page.option_boxes["enemy_bars"]["hp"].click()
    assert not service.settings.enemy_bars
    page.close()


def test_plugin_detection_uses_settings_explicit_check_and_processing_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from unittest.mock import Mock
    from PySide6.QtWidgets import QApplication, QWidget
    from src.ui.main_window.main_window_data_mixin import MainWindowDataMixin

    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    service, _, _, policy = make_service(tmp_path)
    owner.plugin_service = service
    owner.quick_wheel_controller = None
    owner.work_mode_controller = SimpleNamespace(
        check=Mock(), refresh_plugins=Mock(),
        observed=SimpleNamespace(connect=Mock()), plugins_applied=SimpleNamespace(connect=Mock()),
    )
    page = MainWindowDataMixin._page_plugins(owner)
    for allowed in (True, False):
        policy.enabled = allowed
        page.refresh()
        assert page.environment_button.text() == "检测详情"
        page.environment_button.click()
        owner.work_mode_controller.check.assert_called_once_with(show=True, retry_deployment=True)
        owner.work_mode_controller.check.reset_mock()
    owner.work_mode_controller.refresh_plugins.assert_not_called()
    owner.close()
    owner.deleteLater()
    app.processEvents()


def test_legacy_disabled_glow_does_not_override_skill_display_switch(tmp_path):
    path = tmp_path / 'plugins.json'
    path.write_text(json.dumps({'cooldown': True, 'enemy_bars': False,
                                'ready_cue': False, 'hp': False, 'unbalance': True}), encoding='utf-8')
    service, session, core, _ = make_service(tmp_path)
    try:
        service.observe(SimpleNamespace(game_running=True))
        assert core.calls[-1][1]['cooldown'] is True
        assert core.calls[-1][1]['ready_cue'] is True
        assert not service.settings.hp
        service.update(cooldown=False)
        service.apply_current()
        assert core.calls[-1][1]['cooldown'] is False
        assert core.calls[-1][1]['ready_cue'] is False
        assert 'ready_cue' not in json.loads(path.read_text(encoding='utf-8'))
    finally:
        session.close()


def test_enemy_bar_and_visibility_controls(tmp_path):
    from src.features.plugins.page import PluginsPage
    from tests.support.auto_sync_ui_fixture import application, dispose

    app = application()
    active = False
    service, session, core, _ = make_service(tmp_path, probe_dps=lambda: active)
    service.observe(SimpleNamespace(game_running=False))
    applied = []
    page = PluginsPage(service=service, request_apply=lambda: applied.append(True), show_detection=lambda: None)
    try:
        assert set(page.option_boxes["enemy_bars"]) == {"hp", "unbalance"}
        box = page.cards["enemy_bars"][0]
        box.click()
        assert service.settings.enemy_bars and page.cards["enemy_bars"][0].isChecked()
        assert service.settings.payload() == dict(cooldown=False, enemy_bars=True, hp=True, unbalance=True,
                                                  ready_cue=False)
        page.cards["enemy_bars"][0].click()
        assert not box.isChecked() and len(applied) == 2
        assert service.settings.hp and service.settings.unbalance
        page.visibility_toggle.click()
        page.option_boxes["visibility"]["hide_uid"].click()
        assert service.settings.visibility_payload() == dict(anti_fade=True, hide_uid=True)
        assert len(applied) == 4 and not core.calls
        active = True
        service.observe(SimpleNamespace(game_running=False))
        page.refresh()
        assert not page.visibility_toggle.isEnabled()
        assert page.visibility_badge.text() == page.text_catalog.render("plugins.status.dps_paused")
        active = False
        service.observe(SimpleNamespace(game_running=False))
        page.refresh()
        assert page.visibility_toggle.isEnabled() and page.visibility_toggle.isChecked()
        assert page.option_boxes["visibility"]["hide_uid"].isChecked()
    finally:
        session.close()
        dispose(page)
        app.processEvents()


def test_visibility_handoff_and_readback(tmp_path):
    active = False
    service, session, core, policy = make_service(tmp_path, lambda: active)
    core.hello_result["capabilities"].extend(["native_user_visibility_v1", "native_plugins_pause_v1"])
    original = core.call
    state = dict(anti_fade=False, hide_uid=False)
    requests = []

    def reply(method, params=None, **kwargs):
        if method == "native.plugins.pause":
            return dict(params)
        if method != "native.user.visibility":
            return original(method, params, **kwargs)
        requests.append(dict(params))
        state.update(params)
        return dict(state, applied=False, tracked=int(state["hide_uid"]), fade_state="disabled",
                    uid_state="hidden" if state["hide_uid"] else "disabled")

    core.call = reply
    probe = SimpleNamespace(game_running=True)
    service.observe(probe)
    assert not requests
    service.update(visibility=True, anti_fade=False, hide_uid=True)
    service.observe(probe)
    assert service.status_for("visibility") == "运行中"
    assert service.store.load() == service.settings
    assert not session.close_if_idle()
    lease = session.battle_client()
    active = True
    service.observe(probe)
    with pytest.raises(PermissionError):
        service.update(hide_uid=False)
    service.apply_current()
    assert requests == [dict(anti_fade=False, hide_uid=True)] and session.battle_active
    active = False
    service.observe(probe)
    assert requests[1] == requests[0]
    service.apply_current()
    assert requests[2] == {}
    policy.enabled = False
    service.apply_current()
    assert requests[-1] == dict(anti_fade=False, hide_uid=False)
    assert not service.settings.visibility and service.settings.hide_uid
    lease.close()
    session.close()


def test_visibility_no_replay_or_false_success(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    service.update(visibility=True)
    service.observe(SimpleNamespace(game_running=True))
    assert service.status == "当前采集组件不支持隐藏处理"
    core.hello_result["capabilities"].append("native_user_visibility_v1")
    calls = []

    def reply(method, params=None, **kwargs):
        assert method == "native.user.visibility"
        calls.append(params)
        if params:
            raise TimeoutError
        return dict(anti_fade=True, hide_uid=False, fade_state="waiting_camera", uid_state="disabled",
                    applied=False, tracked=0)

    core.call = reply
    service.apply_current()
    assert service.status == "显示未确认"
    service.apply_current()
    assert service.status == "等待可操作场景"
    assert calls == [dict(anti_fade=True, hide_uid=False), {}]
    session.close()


@pytest.mark.parametrize("dps", [True, False, None])
def test_visibility_close_respects_new_dps_owner(tmp_path, dps):
    active = False
    service, session, core, _ = make_service(tmp_path, lambda: active)
    core.hello_result["capabilities"].append("native_user_visibility_v1")
    writes = []

    def user(method, params=None, **kwargs):
        assert method == "native.user.visibility"
        writes.append(params)
        enabled = params["anti_fade"]
        return dict(params, fade_state="applied" if enabled else "disabled", applied=enabled,
                    uid_state="disabled", tracked=0)

    core.call = user
    service.observe(SimpleNamespace(game_running=False))
    service.update(visibility=True)
    service.observe(SimpleNamespace(game_running=True))
    assert service.status == "运行中"
    active = dps
    session.close()
    assert writes == ([dict(anti_fade=True, hide_uid=False)] +
                      ([dict(anti_fade=False, hide_uid=False)] if dps is False else []))


def test_manual_enable_after_idle_probe_and_keep_explicit_off(tmp_path):
    active = False
    service, session, core, policy = make_service(tmp_path, lambda: active)
    policy.allowed = lambda _, automatic=False: not automatic
    core.hello_result["capabilities"].append("native_plugins_pause_v1")
    orig = core.call

    def reply(method, params=None, **kw):
        result = orig(method, params, **kw)
        return dict(params) if method == "native.plugins.pause" else dict(result, controller="calc")

    core.call = reply
    service.observe(SimpleNamespace(game_running=True))
    assert not core.is_running
    service.update(cooldown=True)
    service.apply_current()
    assert service.status_for("cooldown") == "运行中"
    service.update(cooldown=False)
    service.apply_current()
    assert core.is_running and not session.close_if_idle()
    assert core.calls[-1] == ("native.hud.configure", PluginSettings().payload())
    lease = session.battle_client()
    active = True
    service.apply_current()
    assert core.calls[-1] == ("native.plugins.pause", {"paused": True})
    active = False
    service.apply_current()
    assert core.calls[-1] == ("native.hud.configure", PluginSettings().payload())
    assert session.battle_active
    lease.close()
    session.close()


def test_manual_apply_before_detection_is_not_bad_receipt(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    service.update(enemy_bars=True)
    service.apply_current()
    assert not core.is_running and service.status_for("enemy_bars") == "等待游戏"
    session.close()


def test_visibility_open_after_idle_probe_and_confirm_pending_close(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    core.hello_result["capabilities"].append("native_user_visibility_v1")
    service.observe(SimpleNamespace(game_running=True))
    requests = []

    def reply(method, params=None, **kw):
        assert method == "native.user.visibility"
        requests.append(params)
        active = len(requests) < 3
        return dict(anti_fade=active, hide_uid=False, applied=active, tracked=0,
                    fade_state="applied" if active else "disabled", uid_state="disabled")

    core.call = reply
    service.update(visibility=True)
    service.apply_current()
    assert service.status_for("visibility") == "运行中"
    service.update(visibility=False)
    service.apply_current()
    assert service.status_for("visibility") == "关闭显示待确认"
    service.apply_current()
    assert requests[-1] == {} and service.status_for("visibility") == "未启用"
    session.close()


def test_wheel_cannot_enable_empty_enemy_selection(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    service.update(hp=False, unbalance=False)
    with pytest.raises(ValueError):
        service.update(enemy_bars=True)
    assert not service.store.load().enemy_bars and not core.calls
    session.close()


def test_disabled_hud_rechecks_current_controller(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    original = core.call
    owner = "calc"

    def reply(method, params=None, **kw):
        return dict(original(method, params, **kw), controller=owner)

    core.call = reply
    service.update(cooldown=True)
    service.observe(SimpleNamespace(game_running=True))
    service.update(cooldown=False)
    service.apply_current()
    owner = "dps"
    service.apply_current()
    assert service.status_for("cooldown") == "由 DPS Toolkit 控制"
    owner = "calc"
    service.apply_current()
    assert service.status_for("cooldown") == "未启用"
    session.close()


def test_edit_disabled_options_is_not_an_unconfirmed_stop(tmp_path):
    service, session, core, _ = make_service(tmp_path)
    service.observe(SimpleNamespace(game_running=True))
    service.update(hp=False)
    service.apply_current()
    assert service.status_for("enemy_bars") == "未启用"
    assert not core.calls and not core.is_running
    session.close()
