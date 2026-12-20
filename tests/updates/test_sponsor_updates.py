# 验证本机 DPAPI 更新凭据、赞助测试版独立弹窗门禁与 wududev 领票下载流程。
from __future__ import annotations

import hashlib
from io import BytesIO
import json
from time import monotonic, sleep
from types import SimpleNamespace
import urllib.error
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QLineEdit, QMainWindow, QPushButton, QWidget

from src.app.context import AccountContext, AppContext, CallbackAccountLifecycle
from src.features.settings.updates import controller as ui
from src.features.settings.updates import dialogs
from src.features.settings.updates.controller import CalcUpdateController
from src.integrations.preferences.update_credentials_store import UpdateCredentialsStore
from src.integrations.updates import mirror, wududev
from tests.support.auto_sync_ui_fixture import application

NTE_TEST_TIER = "core"
SAMPLE_KEY = "WD-23456-789AB-CDEFG-HJKMN"
SAMPLE_BODY = b"MZ" + b"sponsor-installer-fixture-bytes"
SAMPLE_SHA = hashlib.sha256(SAMPLE_BODY).hexdigest()


class FakeResponse(BytesIO):
    def __init__(self, body: bytes, *, status: int = 200, headers: dict | None = None):
        super().__init__(body)
        self.status = status
        self.headers = {"Content-Length": str(len(body))} if headers is None else headers


def wait_until(predicate, timeout: float = 3.0) -> None:
    end = monotonic() + timeout
    while not predicate() and monotonic() < end:
        application().processEvents()
        sleep(0.005)
    assert predicate(), "赞助更新异步线程未按预期退场"


def make_account(root, identity: str) -> AccountContext:
    return AccountContext(
        identity, identity, root / identity, root / identity / "unused.sqlite3",
        root / identity / "config", root / identity / "shots", root / identity / "logs",
    )


class FakeAccountSettings:
    def __init__(self, path, **kwargs):
        self.values = {"mirror_cdk": "legacy-" + path.parent.name, "never_remind": False}
        self.saved = []

    def load(self, _name):
        return dict(self.values)

    def save(self, _name, values):
        self.saved.append(dict(values))
        self.values = dict(values)
        return dict(values)


def test_dpapi_credentials_store_encrypts_at_rest_and_migrates_once(tmp_path):
    store_path = tmp_path / "config" / "update_credentials.json"
    store = UpdateCredentialsStore(store_path)

    store.set("sponsor_key", SAMPLE_KEY)
    store.set("mirror_cdk", "fixture-mirror-cdk-secret")

    raw_text = store_path.read_text(encoding="utf-8")
    assert SAMPLE_KEY not in raw_text
    assert "fixture-mirror-cdk-secret" not in raw_text
    assert "dpapi:v1:" in raw_text

    reloaded = UpdateCredentialsStore(store_path)
    assert reloaded.get("sponsor_key") == SAMPLE_KEY
    assert reloaded.get("mirror_cdk") == "fixture-mirror-cdk-secret"

    # Existing global Mirror CDK is not overwritten by legacy migration.
    assert reloaded.migrate_legacy_mirror_cdk("old-account-cdk") is False
    assert reloaded.get("mirror_cdk") == "fixture-mirror-cdk-secret"

    # Clearing removes the entry cleanly, then legacy migration succeeds once.
    reloaded.set("mirror_cdk", "")
    assert reloaded.get("mirror_cdk") == ""
    assert reloaded.migrate_legacy_mirror_cdk("old-account-cdk") is True
    assert reloaded.get("mirror_cdk") == "old-account-cdk"


def test_wududev_client_validates_key_format_and_parses_channels(monkeypatch):
    calls = []

    def fake_open(request, _timeout):
        calls.append((request.get_method(), request.full_url, request.data))
        if request.full_url.endswith("/api/versions"):
            return FakeResponse(json.dumps({
                "versions": [{
                    "id": "nte-cycle-1",
                    "title": "异环驱动计算器 99.0.0.20261215T（测试版）· Windows 安装包",
                    "version": "99.0.0.20261215T",
                    "channel": "test",
                    "release_note": "- 测试说明",
                    "status": "active",
                }],
            }).encode("utf-8"))
        if request.full_url.endswith("/api/keys/lookup"):
            raise urllib.error.HTTPError(
                request.full_url, 404, "Not Found", {}, BytesIO(b'{"code":"KEY_INVALID"}'),
            )
        raise AssertionError(f"unexpected url: {request.full_url}")

    monkeypatch.setattr(wududev, "_open", fake_open)

    # Garbage key fails locally without any network request.
    bad = wududev.lookup_wududev_key("https://wududev.com", "not-a-key", "2.4.0")
    assert bad["status"] == "invalid" and calls == []

    # Valid-format nonexistent key gets 404 KEY_INVALID without leaking key.
    missing = wududev.lookup_wududev_key("https://wududev.com", SAMPLE_KEY, "2.4.0")
    assert missing["status"] == "invalid" and SAMPLE_KEY not in repr(missing)

    versions = wududev.fetch_wududev_versions("https://wududev.com", "2.4.0")
    assert versions["has_release"] and versions["is_test"] and versions["newer"]
    assert versions["latest"] == "99.0.0.20261215T" and versions["message"] == "- 测试说明"


def test_sponsor_beta_dialog_is_separate_and_shows_renewal_notice():
    application()
    owner = QWidget()
    try:
        for has_right in (True, False):
            events = []

            def run_dialog(dialog):
                buttons = [b.text() for b in dialog.findChildren(QPushButton)]
                assert "Mirror 下载" not in buttons and "网盘下载" not in buttons
                labels = "\n".join(lbl.text() for lbl in dialog.findChildren(QLabel))
                assert "赞助测试版" in labels
                if has_right:
                    assert "暂未包含本期下载权益" not in labels
                    next(b for b in dialog.findChildren(QPushButton) if b.text() == "赞助下载").click()
                else:
                    assert "暂未包含本期下载权益" in labels
                    assert "赞助下载" not in buttons
                    next(b for b in dialog.findChildren(QPushButton) if b.text() == "前往赞助续费").click()
                for box in dialog.findChildren(QCheckBox):
                    box.setChecked(True)
                return 0

            with patch.object(QDialog, "exec", run_dialog):
                result = dialogs.show_sponsor_beta_dialog(
                    owner, "", {"latest": "99.0.0.20261215T", "message": "- 测试版内容"}, "2.4.0",
                    has_download_right=has_right,
                    start_sponsor_download=lambda: events.append("download"),
                    open_sponsor_page=lambda url: events.append(("sponsor_url", url)),
                )
            assert result == {"changed": True, "never_remind": True, "ignored_version": "99.0.0.20261215T"}
            if has_right:
                assert events == ["download"]
            else:
                assert events == [("sponsor_url", "https://wududev.com/tools/nte-drive-calc/sponsor/")]
    finally:
        owner.deleteLater()
        application().processEvents()


@pytest.mark.parametrize("key_state", ["empty", "invalid_key", "expired_real_key", "active_real_key"])
def test_beta_notification_gating_and_global_credential_persistence(tmp_path, monkeypatch, key_state):
    application()
    window = QMainWindow()
    context = AppContext(SimpleNamespace(), make_account(tmp_path, "first"), settings_factory=FakeAccountSettings)
    store = UpdateCredentialsStore(tmp_path / "config" / "update_credentials.json")
    if key_state != "empty":
        store.set("sponsor_key", SAMPLE_KEY)

    control = CalcUpdateController(
        identity_provider=lambda: (context.account.active_account_id, context.generation),
        load_settings=lambda: context.account_settings.load("update"),
        save_settings=lambda values: context.account_settings.save("update", values),
        style_sheet=lambda: "", show_group=lambda: None, show_netdisk=lambda _links: None,
        request_close=lambda: None, parent=window, credential_store=store,
    )
    widgets = QLabel(), QPushButton(), QPushButton(), QLineEdit(), QPushButton(), QLineEdit()
    control.bind_view(
        status=widgets[0], check_button=widgets[1], download_button=widgets[2], cdk_editor=widgets[3],
        sponsor_download_button=widgets[4], sponsor_key_editor=widgets[5],
    )
    context.register_account_lifecycle(CallbackAccountLifecycle(
        is_running=lambda: False, stop=control.stop_for_account,
        rebuild=lambda _account: control.rebuild_account(), start=lambda: None,
    ))

    # Switching accounts keeps global credentials intact and migrates legacy Mirror CDK once.
    assert widgets[3].text() == "legacy-first"
    context.switch_account(make_account(tmp_path, "second"))
    assert widgets[3].text() == "legacy-first"
    assert widgets[5].text() == ("" if key_state == "empty" else SAMPLE_KEY)

    redeem_called = []
    beta_prompts = []
    stable_prompts = []

    def fake_open(request, _timeout):
        url = request.full_url
        if "/latest?" in url:
            return FakeResponse(json.dumps({"code": 0, "data": {"version_name": "2.4.0"}}).encode("utf-8"))
        if url.endswith("/api/versions"):
            return FakeResponse(json.dumps({
                "versions": [{
                    "id": "nte-cycle-1",
                    "title": "异环驱动计算器 99.0.0.20261215T（测试版）· Windows 安装包",
                    "version": "99.0.0.20261215T",
                    "channel": "test",
                    "release_note": "- 测试版更新",
                    "status": "active",
                }],
            }).encode("utf-8"))
        if url.endswith("/api/keys/lookup"):
            if key_state == "invalid_key":
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, BytesIO(b'{"code":"KEY_INVALID"}'))
            if key_state == "expired_real_key":
                return FakeResponse(json.dumps({
                    "status": "active", "is_lifetime": False, "version_credits_remaining": 0,
                    "owned_versions": [{"id": "nte-2-3-0", "title": "old", "status": "retired"}],
                }).encode("utf-8"))
            return FakeResponse(json.dumps({
                "status": "active", "is_lifetime": True, "version_credits_remaining": 0,
                "owned_versions": [],
            }).encode("utf-8"))
        if url.endswith("/api/redeem"):
            redeem_called.append(True)
            raise AssertionError("check() must never call /api/redeem")
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(mirror, "_open", fake_open)
    monkeypatch.setattr(wududev, "_open", fake_open)
    monkeypatch.setattr(ui.QMessageBox, "information", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        ui.dialogs, "show_sponsor_beta_dialog",
        lambda *_args, **kwargs: (beta_prompts.append(kwargs["has_download_right"]), {"changed": False})[1],
    )
    monkeypatch.setattr(
        ui.dialogs, "show_update_dialog",
        lambda *_args, **_kwargs: (stable_prompts.append(True), {"changed": False})[1],
    )
    try:
        control.check(manual=True)
        wait_until(lambda: not control.is_running())
        assert redeem_called == []
        assert stable_prompts == []
        if key_state in ("empty", "invalid_key"):
            assert beta_prompts == []
        elif key_state == "expired_real_key":
            assert beta_prompts == [False]
        else:
            assert beta_prompts == [True]
    finally:
        control.begin_close()
        wait_until(lambda: not control.is_running())
        window.close()
        window.deleteLater()
        for widget in widgets:
            widget.deleteLater()
        application().processEvents()


def test_sponsor_download_credit_confirm_and_verified_dispatch(tmp_path, monkeypatch):
    application()
    window = QMainWindow()
    context = AppContext(SimpleNamespace(), make_account(tmp_path, "first"), settings_factory=FakeAccountSettings)
    store = UpdateCredentialsStore(tmp_path / "config" / "update_credentials.json")
    store.set("sponsor_key", SAMPLE_KEY)

    closes = []
    control = CalcUpdateController(
        identity_provider=lambda: (context.account.active_account_id, context.generation),
        load_settings=lambda: context.account_settings.load("update"),
        save_settings=lambda values: context.account_settings.save("update", values),
        style_sheet=lambda: "", show_group=lambda: None, show_netdisk=lambda _links: None,
        request_close=lambda: closes.append(True), parent=window, credential_store=store,
    )
    widgets = QLabel(), QPushButton(), QPushButton(), QLineEdit(), QPushButton(), QLineEdit()
    control.bind_view(
        status=widgets[0], check_button=widgets[1], download_button=widgets[2], cdk_editor=widgets[3],
        sponsor_download_button=widgets[4], sponsor_key_editor=widgets[5],
    )

    redeem_bodies = []
    popen_calls = []
    token = "a" * 64

    def fake_open(request, _timeout):
        url = request.full_url
        if url.endswith("/api/versions"):
            return FakeResponse(json.dumps({
                "versions": [{
                    "id": "nte-cycle-1", "title": "异环驱动计算器 99.0.0 · Windows 安装包",
                    "version": "99.0.0", "channel": "stable", "status": "active",
                }],
            }).encode("utf-8"))
        if url.endswith("/api/redeem"):
            body = json.loads(request.data.decode("utf-8"))
            redeem_bodies.append(body)
            if not body.get("use_version_credit"):
                raise urllib.error.HTTPError(url, 409, "Conflict", {}, BytesIO(b'{"code":"VERSION_CREDIT_CONFIRM"}'))
            return FakeResponse(json.dumps({
                "download_url": f"/api/download/{token}",
                "expires_at": 9999999999,
                "filename": "NTE_Drive_Calc_Setup_99.0.0.exe",
                "size_bytes": len(SAMPLE_BODY),
                "sha256": SAMPLE_SHA,
            }).encode("utf-8"))
        if url == f"https://wududev.com/api/download/{token}":
            assert request.get_header("Range") is None
            return FakeResponse(SAMPLE_BODY)
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(mirror.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(mirror, "_open", fake_open)
    monkeypatch.setattr(wududev, "_open", fake_open)
    monkeypatch.setattr(mirror.subprocess, "Popen", lambda *args, **kwargs: popen_calls.append(args))
    monkeypatch.setattr(ui.dialogs, "_confirm_sponsor_version_credit_dialog", lambda *_args: True)

    try:
        control.start_sponsor_download()
        wait_until(lambda: len(popen_calls) == 1 and not control.is_running())
        assert len(redeem_bodies) == 2
        assert redeem_bodies[0]["use_version_credit"] is False
        assert redeem_bodies[1]["use_version_credit"] is True
        assert redeem_bodies[0]["client_request_id"] == redeem_bodies[1]["client_request_id"]
        assert closes == [True]
    finally:
        control.begin_close()
        wait_until(lambda: not control.is_running())
        window.close()
        window.deleteLater()
        for widget in widgets:
            widget.deleteLater()
        application().processEvents()


def test_latest_release_not_first_row(monkeypatch):
    versions = [
        dict(id="old", status="active", version="2.4.0"),
        dict(id="previous", status="active", version="2.6.0.202612191055T"),
        dict(id="latest", status="active", version="2.6.0.20261220T"),
        dict(id="removed", status="inactive", version="3.1.0"),
        dict(id="stable", status="active", version="2.5.0"),
    ]
    monkeypatch.setattr(wududev, "_request_json", lambda *a, **k: (200, {"versions": versions}))
    result = wududev.fetch_wududev_versions("https://synthetic.invalid", "2.3.0")
    assert result["version_id"] == "latest"
    assert result["stable"]["version_id"] == "stable"
    assert result["beta"]["version_id"] == "latest"
