# 用真实 Qt 线程和合成传输验证更新的代次、物理关闭、末端取消与一次派发。
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel, QLineEdit, QMainWindow, QPushButton

from tests.support.auto_sync_ui_fixture import application
from tests.support.auto_sync_ui_fixture import dispose
from src.app.context import AccountContext, AppContext, CallbackAccountLifecycle
from src.features.settings.updates.controller import CalcUpdateController
from src.features.settings.updates import controller as ui
from src.integrations.updates import mirror
from src.ui.app import MainWindow


def wait_until(predicate, timeout=3):
    end = monotonic() + timeout
    while not predicate() and monotonic() < end:
        application().processEvents()
        sleep(.005)
    assert predicate(), "合成更新线程未按预期退场"


def account(root, identity):
    return AccountContext(identity, identity, root / identity, root / identity / "unused.sqlite3",
                          root / identity / "config", root / identity / "shots", root / identity / "logs")


class Settings:
    def __init__(self, path, **kwargs):
        self.values = {"mirror_cdk": path.parent.name, "never_remind": False}
        self.saved = []

    def load(self, _name):
        return dict(self.values)

    def save(self, _name, values):
        self.saved.append(dict(values))
        self.values = dict(values)
        return dict(values)


class Response(BytesIO):
    def __init__(self, body):
        super().__init__(body)
        self.headers = {"Content-Length": str(len(body))}


@pytest.fixture
def owner(tmp_path, monkeypatch):
    application()
    window = QMainWindow()
    context = AppContext(SimpleNamespace(), account(tmp_path, "first"), settings_factory=Settings)
    closes = []
    control = CalcUpdateController(identity_provider=lambda: (context.account.active_account_id, context.generation),
        load_settings=lambda: context.account_settings.load("update"),
        save_settings=lambda values: context.account_settings.save("update", values),
        style_sheet=lambda: "", show_group=lambda: None, show_netdisk=lambda _links: None,
        request_close=lambda: closes.append(True), parent=window)
    view = QLabel(), QPushButton(), QPushButton(), QLineEdit()
    control.bind_view(status=view[0], check_button=view[1], download_button=view[2], cdk_editor=view[3])
    context.register_account_lifecycle(CallbackAccountLifecycle(is_running=lambda: False,
        stop=control.stop_for_account, rebuild=lambda _account: control.rebuild_account(), start=lambda: None))
    monkeypatch.setattr(mirror.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(ui.dialogs, "_show_mirror_project_download_dialog", lambda *_args: None)
    monkeypatch.setattr(ui.QMessageBox, "warning", lambda *_args: None)
    yield SimpleNamespace(control=control, context=context, closes=closes, view=view, window=window)
    control.begin_close()
    wait_until(lambda: not control.is_running())
    window.close()
    window.deleteLater()
    for widget in view:
        widget.deleteLater()
    application().processEvents()


@pytest.mark.parametrize("transition", ["account", "aba", "close"])
def test_revoke_inflight_check_keeps_physical_owner_and_discards_result(owner, monkeypatch, tmp_path, transition):
    entered, release = Event(), Event()
    class HeldResponse(Response):
        def read1(self, size):
            entered.set()
            assert release.wait(2)
            return super().read1(size)
    monkeypatch.setattr(mirror, "_open", lambda *_args: HeldResponse(
        b'{"code":0,"data":{"version_name":"99.0.0"}}'))
    prompts = []
    monkeypatch.setattr(ui.dialogs, "show_update_dialog", lambda *_args, **_kwargs: prompts.append(True))
    owner.control.check()
    assert entered.wait(1)
    if transition == "close":
        owner.control.begin_close()
    else:
        owner.context.switch_account(account(tmp_path, "second"))
        if transition == "aba":
            owner.context.switch_account(account(tmp_path, "first"))
    assert owner.control.is_running()
    release.set()
    wait_until(lambda: not owner.control.is_running())
    assert prompts == [] and owner.closes == []
    assert owner.control._check is None


def test_rebuild_uses_published_settings_before_account_changed_notification(owner, tmp_path):
    old_settings = owner.context.account_settings
    observed = []
    owner.context.subscribe_account_changed(lambda event: observed.append(owner.view[3].text()))
    owner.context.switch_account(account(tmp_path, "second"))
    assert observed == ["second"] and owner.context.account_settings is not old_settings
    owner.view[3].setText("second-edited")
    owner.control.save_cdk()
    assert old_settings.saved == []
    assert owner.context.account_settings.saved[-1]["mirror_cdk"] == "second-edited"


def prepare_download(owner, monkeypatch):
    def response(request, _timeout):
        if "/latest?" in request.full_url:
            return Response(json.dumps({"code": 0, "data": {"version_name": "99.0.0",
                "url": "https://synthetic.invalid/setup"}}).encode())
        return Response(b"MZfixture")
    monkeypatch.setattr(mirror, "_open", response)
    owner.control.start_download()
    wait_until(lambda: owner.control._pending_launch is not None)
    owner.control._launch_timer.stop()
    return owner.control._pending_launch[1]


def test_check_failure_preserves_active_download_cancel_control(owner, monkeypatch):
    check_entered, check_release, data_entered, data_release = Event(), Event(), Event(), Event()
    class HeldResponse(Response):
        def __init__(self, body, entered, release):
            super().__init__(body)
            self.entered, self.release = entered, release
        def read1(self, size):
            self.entered.set()
            assert self.release.wait(3)
            return super().read1(size)
    def opening(request, _timeout):
        if "/latest?" in request.full_url:
            if "cdk=" not in request.full_url:
                return HeldResponse(b'{"code":1}', check_entered, check_release)
            return Response(json.dumps({"code": 0, "data": {"version_name": "99.0.0",
                "url": "https://synthetic.invalid/setup"}}).encode())
        return HeldResponse(b"MZfixture", data_entered, data_release)
    monkeypatch.setattr(mirror, "_open", opening)
    calls = []
    monkeypatch.setattr(mirror.subprocess, "Popen", lambda *_args, **_kwargs: calls.append(True))
    try:
        owner.control.check()
        wait_until(check_entered.is_set)
        assert owner.view[2].isEnabled()
        owner.control.start_download()
        wait_until(lambda: data_entered.is_set() and owner.control._progress_dialog is not None)
        progress = owner.control._progress_dialog
        check_release.set()
        wait_until(lambda: owner.control._check is None)
        # 两个请求可合法并行；检查失败不得撤掉下载所属的唯一取消入口。
        assert owner.control._progress_dialog is progress and progress.isVisible()
        assert not owner.control._download.cancelled.is_set()
        cancel = next(button for button in progress.findChildren(QPushButton) if button.text() == "取消")
        cancel.click()
        assert owner.control._download.cancelled.is_set() and owner.control.is_running()
        data_release.set()
        wait_until(lambda: not owner.control.is_running())
        assert not calls and not owner.closes
    finally:
        owner.control.cancel_download()
        check_release.set()
        data_release.set()
        wait_until(lambda: not owner.control.is_running())


@pytest.mark.parametrize("transition", ["account", "cancel", "replace", "success"])
def test_full_download_pending_dispatch_rechecks_authority_and_bytes(owner, monkeypatch, tmp_path, transition):
    receipt = prepare_download(owner, monkeypatch)
    calls = []
    monkeypatch.setattr(mirror.subprocess, "Popen", lambda *args, **kwargs: calls.append(args))
    if transition == "account":
        owner.context.switch_account(account(tmp_path, "second"))
    elif transition == "cancel":
        owner.control.cancel_download()
    elif transition == "replace":
        replacement = receipt.path.with_suffix(".tmp")
        replacement.write_bytes(b"MZreplacement")
        replacement.replace(receipt.path)
    owner.control._dispatch()
    wait_until(lambda: not owner.control.is_running())
    owner.control._dispatch()  # 已消费/失效的 timer 迟到一次也没有二次派发。
    assert len(calls) == (1 if transition == "success" else 0)
    assert len(owner.closes) == (1 if transition == "success" else 0)
    if transition == "replace":
        assert receipt.path.read_bytes() == b"MZreplacement"
    elif transition != "success":
        assert not receipt.path.exists()


def test_final_digest_is_background_cancellable_and_keeps_event_loop_live(owner, monkeypatch):
    receipt = prepare_download(owner, monkeypatch)
    entered, release = Event(), Event()
    original_open = Path.open
    class BlockedRead:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            self.stream.close()
        def fileno(self):
            return self.stream.fileno()
        def read(self, size):
            entered.set()
            assert release.wait(2)
            return self.stream.read(size)
    def opening(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        return BlockedRead(stream) if path == receipt.path and args == ("rb",) else stream
    monkeypatch.setattr(Path, "open", opening)
    calls, heartbeat = [], []
    monkeypatch.setattr(mirror.subprocess, "Popen", lambda *args, **kwargs: calls.append(args))
    owner.control._dispatch()
    assert entered.wait(1)
    def cancel_from_ui():
        heartbeat.append(True)
        owner.control.cancel_download()
    QTimer.singleShot(0, owner.control, cancel_from_ui)
    wait_until(lambda: bool(heartbeat))
    assert owner.control.is_running()
    release.set()
    wait_until(lambda: not owner.control.is_running())
    assert not calls and not owner.closes and not receipt.path.exists()


def test_update_preferences_from_stale_dialog_do_not_write_new_account(owner, monkeypatch, tmp_path):
    settings = owner.context.account_settings
    def show(*_args, **_kwargs):
        owner.context.switch_account(account(tmp_path, "second"))
        return {"changed": True, "never_remind": True, "ignored_version": "99.0.0"}
    monkeypatch.setattr(ui.dialogs, "show_update_dialog", show)
    monkeypatch.setattr(mirror, "_open", lambda *_args: Response(
        b'{"code":0,"data":{"version_name":"99.0.0"}}'))
    owner.control.check()
    wait_until(lambda: not owner.control.is_running())
    assert settings.saved == [] and owner.context.account_settings.saved == []


def test_actual_mainwindow_close_waits_for_owned_update_thread(owner, monkeypatch):
    class CloseHost(MainWindow):
        def __init__(self):
            QMainWindow.__init__(self)
    host = CloseHost()
    noop = lambda *_args: None
    idle = SimpleNamespace(close=noop, stop=noop, begin_close=noop, deactivate=noop, is_running=lambda: False)
    host.equipment_persistence_controller = SimpleNamespace(defer_transition=lambda *_args, **_kwargs: False, close=noop)
    host.basic_weight_page = SimpleNamespace(task_owner=None, is_dirty=lambda: False, close_tasks=noop)
    for name in ("scanning_controller", "team_controller", "workshop_refresh_controller",
                 "_ui_latency_timer", "dashboard_controller", "identification_controller", "role_suit_matching",
                 "performance_controller", "character_profile_sync_controller", "auto_sync_controller",
                 "work_mode_controller", "battle_report_controller", "_mod_plugin_loading_service",
                 "static_catalog_page", "global_hotkey_manager"):
        setattr(host, name, idle)
    host.toolbox_page = SimpleNamespace(shutdown=noop)
    for name in ("_stop_inventory_sync", "_unregister_inventory_sync_lifecycle", "_unregister_character_profile_sync",
                 "_account_context_unsubscribe", "_unregister_page_tasks", "_unregister_toolbox_lifecycle",
                 "_unregister_warehouse_reads", "_unregister_equipment_persistence", "_unregister_calc_updates"):
        setattr(host, name, noop)
    host._log_enabled, host._qt_log_sink_id = False, None
    host._application_log_context = ui.OperationContext.create("application")
    host.calc_update_controller = owner.control
    owner.control.setParent(host)
    entered, release = Event(), Event()
    class HeldResponse(Response):
        def read1(self, size):
            entered.set()
            assert release.wait(2)
            return super().read1(size)
    monkeypatch.setattr(mirror, "_open", lambda *_args: HeldResponse(b"{}"))
    owner.control.check()
    try:
        assert entered.wait(1)
        assert host.close() is False and owner.control.is_running()
        release.set()
        wait_until(lambda: not owner.control.is_running())
        assert host.close() is True
    finally:
        # 本例的真实更新线程须物理退场，再归还 parent；失败也不遗留半构造窗口。
        release.set()
        wait_until(lambda: not owner.control.is_running())
        owner.control.setParent(owner.window)
        dispose(host)


def test_ignored_beta_cannot_mask_mirror(owner, monkeypatch):
    control = owner.control
    beta = dict(has_release=True, newer=True, is_test=True, latest="99.0.0.20261221T", version_id="beta")
    monkeypatch.setattr(control, "_load", lambda: {"ignored_version": beta["latest"]})
    monkeypatch.setattr(control, "_read_credential", lambda _: "fixture")
    monkeypatch.setattr(ui, "fetch_update_info", lambda *a, **k: dict(has_release=True, newer=True, latest="98.0.0"))
    monkeypatch.setattr(ui, "fetch_wududev_versions", lambda *a, **k: beta)
    monkeypatch.setattr(ui, "lookup_wududev_key", lambda *a, **k: dict(status="valid", is_lifetime=True))
    seen = []
    monkeypatch.setattr(ui.dialogs, "show_update_dialog", lambda *a, **k: seen.append(a[2]["latest"]) or {})
    control.check(manual=False)
    wait_until(lambda: not control.is_running())
    assert seen == ["98.0.0"]


def test_banner_runs_when_reminders_off_without_mirror(owner, monkeypatch):
    control = owner.control
    flags = []
    control.bind_sponsor_banner(flags.append)
    monkeypatch.setattr(control, "_load", lambda: {"never_remind": True})
    calls = []
    monkeypatch.setattr(ui, "fetch_update_info", lambda *a, **k: calls.append("mirror"))
    monkeypatch.setattr(ui, "fetch_wududev_versions", lambda *a, **k: dict(
        has_release=True, newer=True, is_test=True, latest="99.1.0.20261221T", version_id="beta"))
    monkeypatch.setattr(ui.dialogs, "show_sponsor_beta_dialog", lambda *a, **k: calls.append("dialog") or {})
    control.startup()
    assert control._startup_timer.isActive()
    control._startup_timer.stop()
    control._startup_ready()
    wait_until(lambda: not control.is_running())
    assert flags == [True] and calls == []


@pytest.mark.parametrize("broken,expected", [("", "beta"), ("sponsor", "stable"), ("mirror", "beta")])
def test_parallel_updates_pick_one_prompt_and_isolate_failures(owner, monkeypatch, broken, expected):
    control = owner.control
    seen, flags = [], []
    control.bind_sponsor_banner(flags.append)
    monkeypatch.setattr(control, "_read_credential", lambda _: "fixture")
    monkeypatch.setattr(ui, "lookup_wududev_key", lambda *a, **k: dict(status="valid", is_lifetime=True))
    entered, release = Event(), Event()

    def slow(*a, **k):
        entered.set()
        if not release.wait(3) or broken == "mirror":
            raise TimeoutError()
        return dict(has_release=True, newer=True, latest="98.0.0")

    def sponsor(*a, **k):
        if broken == "sponsor":
            raise TimeoutError()
        return dict(has_release=True, newer=True, is_test=True, latest="99.1.0.20261221T", version_id="beta")

    monkeypatch.setattr(ui, "fetch_update_info", slow)
    monkeypatch.setattr(ui, "fetch_wududev_versions", sponsor)
    monkeypatch.setattr(ui.dialogs, "show_update_dialog", lambda *a, **k: seen.append("stable") or {})
    monkeypatch.setattr(ui.dialogs, "show_sponsor_beta_dialog", lambda *a, **k: seen.append("beta") or {})
    control.check(manual=False)
    try:
        assert entered.wait(1)
        if broken != "sponsor":
            wait_until(lambda: bool(flags), timeout=1)
            assert not seen
    finally:
        release.set()
    wait_until(lambda: not control.is_running())
    assert seen == [expected]


@pytest.mark.parametrize("change", ["other-channel", "replaced", "match"])
def test_sponsor_target_frozen_before_redeem(owner, monkeypatch, change):
    control = owner.control
    target = dict(latest="99.0.0", version_id="stable-id", is_test=False, has_release=True)
    live = dict(latest="100.0.0.20261220T", is_test=True, version_id="test-id", has_release=True)
    if change != "other-channel":
        live["stable"] = dict(target, version_id="changed" if change == "replaced" else "stable-id")
    redeemed = []
    monkeypatch.setattr(control, "_read_credential", lambda _: "fixture")
    monkeypatch.setattr(ui, "fetch_wududev_versions", lambda *a, **k: live)
    monkeypatch.setattr(ui, "redeem_wududev_download", lambda *a, **k: redeemed.append(a[2]) or {"ok": False})
    monkeypatch.setattr(ui.dialogs, "_show_sponsor_download_error_dialog", lambda *a: None)
    control.start_sponsor_download(target=target)
    wait_until(lambda: not control.is_running())
    assert redeemed == (["stable-id"] if change == "match" else [])


def test_notice_defers_prompt_until_dismissed(owner, monkeypatch):
    shade = QLabel(owner.window)
    shade.setObjectName("urgentShade")
    prompts = []
    monkeypatch.setattr(ui, "fetch_update_info", lambda *a, **k: dict(has_release=True, newer=True, latest="98.0.0"))
    monkeypatch.setattr(ui.dialogs, "show_update_dialog", lambda *a, **k: prompts.append(True) or {})
    owner.control.check(manual=False)
    wait_until(lambda: not owner.control.is_running())
    assert not prompts
    shade.setParent(None)
    shade.deleteLater()
    wait_until(lambda: bool(prompts))
    assert prompts == [True]


def test_sponsor_plan_anchor_opens_settings_and_focuses_editor(owner, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from unittest.mock import Mock

    window = owner.window
    window._go = Mock()
    window._nav_key_for_index = lambda _: "settings"
    window.stack = Mock()
    window._settings_scroll = Mock()
    window._sponsor_key_edit = Mock()

    def click(dialog):
        hint = next(w for w in dialog.findChildren(QLabel) if 'href="sponsor-update"' in w.text())
        assert "赞助更新</a>" in hint.text()
        hint.linkActivated.emit("sponsor-update")

    monkeypatch.setattr(QDialog, "exec", click)
    owner.control.open_sponsor_plan_dialog()
    wait_until(lambda: window._sponsor_key_edit.setFocus.called)
    window._go.assert_called_once_with("settings")
    assert window._settings_scroll.ensureWidgetVisible.call_args.args[0] is window._sponsor_key_edit


def test_mirror_never_downloads_another_version_than_prompt(owner, monkeypatch):
    starts = []
    monkeypatch.setattr(ui, "fetch_update_info", lambda *a, **k: dict(
        latest="99.2.0", url="https://synthetic.invalid/installer"))
    monkeypatch.setattr(owner.control, "_begin_installer_download", lambda *a, **k: starts.append(a))
    owner.control.start_download(target={"latest": "99.1.0"})
    wait_until(lambda: not owner.control.is_running())
    assert not starts and owner.control._download is None
