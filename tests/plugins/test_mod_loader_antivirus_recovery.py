# 验证 Mod Loader 被安全软件隔离/拦截时与 D3D12/Core 解耦，并触发自助恢复引导。
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLabel, QPushButton, QWidget

from src.integrations.components import mod_loader
from src.integrations.components.loader_workspace import inspect_native_loader_workspace
from src.integrations.components.native_plugin_bundle import (
    NATIVE_PLUGIN_CAPABILITIES,
    inspect_native_plugin_bundle,
    resolve_bundled_native_core,
)
from src.services.components.loader_service import ModPluginLoadingError, ModPluginLoadingService
from src.ui.controllers import mod_loader_recovery_dialog as recovery_dialog
from src.ui.controllers import native_plugin_deployment_ui as native_ui


def _make_bundle_with_loader(tmp_path: Path):
    root = tmp_path / "application"
    roles = {
        "host": "native/d3d12.dll",
        "capture_plugin": "native/NTE_Capture.dll",
        "core": "native/nte-core.exe",
        "capture_license": "licenses/native-capture/LICENSE",
        "capture_source": "licenses/native-capture/SOURCE.md",
        "core_license": "licenses/nte-core/LICENSE",
        "core_source": "licenses/nte-core/SOURCE.md",
        "loader": "nte-mod-loader.exe",
        "loader_license": "licenses/mod-loader/LICENSE",
        "loader_source": "licenses/mod-loader/SOURCE.md",
    }
    for role, relative in roles.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("synthetic fixture: " + role).encode())
    payload = {
        "protocol_version": 1,
        "layout": "native-capture-v1",
        "capture_protocol_version": 1,
        "source_commits": {"capture": "a" * 40, "core": "b" * 40, "loader": "e" * 40},
        "input_digests": {"capture": "c" * 64, "core": "d" * 64},
        "capabilities": sorted(NATIVE_PLUGIN_CAPABILITIES),
        "roles": roles,
        "files": {
            relative: hashlib.sha256((root / relative).read_bytes()).hexdigest()
            for relative in roles.values()
        },
        "file_sizes": {relative: (root / relative).stat().st_size for relative in roles.values()},
    }
    (root / "component-bundle.json").write_text(json.dumps(payload), encoding="utf-8")
    return root, payload


def test_missing_mod_loader_does_not_block_d3d12_or_core_but_blocks_loader_path(tmp_path):
    root, payload = _make_bundle_with_loader(tmp_path)
    (root / payload["roles"]["loader"]).unlink()

    d3d_bundle = inspect_native_plugin_bundle(root)
    assert d3d_bundle.ready is True
    assert d3d_bundle.loader_checked is False
    assert d3d_bundle.loader_issues == ()
    assert resolve_bundled_native_core(root) == root / payload["roles"]["core"]

    loader_bundle = inspect_native_plugin_bundle(root, include_loader=True)
    assert loader_bundle.ready is True
    assert loader_bundle.loader_ready is False
    assert loader_bundle.loader_issues

    workspace = inspect_native_loader_workspace(application_root=root, workspace_path=root / "config/native-loader")
    assert workspace.files_compatible is False
    assert workspace.loader_missing is True

    # 只读状态无需执行授权。先验证无授权的预检会被拒绝，再核对授权后的缺件原因。
    service = ModPluginLoadingService(application_root=root, game_running=lambda: False)
    assert service.snapshot(bundle_inspection=loader_bundle).phase == "missing_loader"
    with pytest.raises(PermissionError):
        service.require_native_loader_supported()
    guard = Mock()
    authorized = ModPluginLoadingService(application_root=root, game_running=lambda: False, operation_guard=guard)
    with pytest.raises(ModPluginLoadingError) as exc_info:
        authorized.require_native_loader_supported()
    guard.assert_called_once_with("native_load")
    assert exc_info.value.reason == mod_loader.LOADER_REASON_MISSING


def test_tampered_mod_loader_is_ignored_in_d3d12_mode_but_rejected_in_loader_mode(tmp_path):
    root, payload = _make_bundle_with_loader(tmp_path)
    (root / payload["roles"]["loader"]).write_bytes(b"tampered bytes")

    assert inspect_native_plugin_bundle(root).ready is True
    loader_bundle = inspect_native_plugin_bundle(root, include_loader=True)
    assert loader_bundle.ready is False
    assert loader_bundle.loader_ready is False


def test_probe_mod_loader_classifies_winerror_225_as_security_block(tmp_path, monkeypatch):
    fake_loader = tmp_path / "nte-mod-loader.exe"
    fake_loader.write_bytes(b"stub")
    error = OSError("blocked by antivirus")
    error.winerror = 225
    monkeypatch.setattr(mod_loader.subprocess, "run", Mock(side_effect=error))

    with pytest.raises(mod_loader.ModLoaderRuntimeError) as exc_info:
        mod_loader.probe_mod_loader_capabilities(fake_loader)
    assert exc_info.value.reason == mod_loader.LOADER_REASON_BLOCKED_BY_SECURITY


def test_recovery_dialog_all_buttons_trigger_real_actions(tmp_path):
    QApplication.instance() or QApplication([])
    events: list[tuple[str, object]] = []

    class Host(QWidget):
        def _open_url(self, url: str):
            events.append(("url", url))

        def _show_netdisk_download_dialog(self, links):
            events.append(("netdisk", len(links)))

    owner = Host()
    loader_path = tmp_path / "nte-mod-loader.exe"
    try:
        def interact(dialog: QDialog):
            by_text = {b.text(): b for b in dialog.findChildren(QPushButton)}
            assert by_text["复制目录路径"].objectName() == "btnAction"
            by_text["GitHub 下载"].click()
            by_text["网盘下载"].click()
            by_text["打开目标目录"].click()
            by_text["复制目录路径"].click()
            by_text["切换为 D3D12"].click()
            return int(QDialog.DialogCode.Accepted)

        with patch.object(QDialog, "exec", interact):
            result = recovery_dialog.show_mod_loader_recovery_dialog(
                owner,
                reason=mod_loader.LOADER_REASON_MISSING,
                loader_path=loader_path,
                on_switch_to_d3d12=lambda: events.append(("switch", "native-capture")),
                open_directory=lambda path: events.append(("open_dir", path)),
            )
        assert result is True
        assert any(kind == "url" and "github.com" in str(val) for kind, val in events)
        assert any(kind == "netdisk" and val > 0 for kind, val in events)
        assert ("open_dir", loader_path) in events
        assert ("switch", "native-capture") in events
        assert QApplication.clipboard().text() == str(loader_path.parent)
    finally:
        owner.deleteLater()


def test_apply_loader_status_reveals_recovery_button_only_when_loader_missing():
    QApplication.instance() or QApplication([])
    window = QWidget()
    combo = QComboBox(window)
    combo.addItem("D3D12", "native-capture")
    combo.addItem("Mod Loader", "loader")
    combo.setCurrentIndex(1)
    status_label = QLabel(window)
    recovery_btn = QPushButton(window)
    recovery_btn.setVisible(False)
    window._equipment_plugin_loading_method_combo = combo
    window._equipment_plugin_status_label = status_label
    window._equipment_plugin_recovery_button = recovery_btn
    try:
        native_ui.apply_loader_status(
            window,
            SimpleNamespace(files_compatible=False, issues=("missing loader",), loader_missing=True),
        )
        assert recovery_btn.isVisibleTo(window) is True
        assert "nte-mod-loader.exe" in status_label.text()

        native_ui.apply_loader_status(
            window,
            SimpleNamespace(files_compatible=True, issues=(), loader_missing=False),
        )
        assert recovery_btn.isVisibleTo(window) is False
    finally:
        window.deleteLater()
