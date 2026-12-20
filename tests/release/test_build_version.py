# 验证测试版构建版本号选择、交互回退、冻结态注入及三个构建入口的接线。
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import build_installer
from tests.components.test_native_component_bundle_build import native_source, prepare
from tests.release.portable_fixture import add_app_requirements
from tests.release.test_packaging_scripts import executable_inputs  # noqa: F401
from tools.release import app_bundle_validation as common
from tools.release import build_portable
from tools.release.build_version import (
    can_prompt_interactively,
    is_test_version,
    make_test_version,
    resolve_build_version,
    validate_build_version,
    write_version_runtime_hook,
)
from tools.release.onedir_inputs import verify_onedir_receipt, write_onedir_receipt


NTE_TEST_TIER = "core"
ROOT = Path(__file__).resolve().parents[2]


def test_make_and_validate_build_version():
    fixed = datetime(2026, 12, 17, 1, 5)
    assert make_test_version("2.5.0", now=fixed) == "2.5.0.202612170105T"
    # 即使基线本身已是测试版，仍按三段正式号重新生成分钟级测试版本。
    assert make_test_version("2.5.0.202612161200T", now=fixed) == "2.5.0.202612170105T"
    assert is_test_version("2.5.0.202612170105T")
    assert is_test_version("2.5.0.20261217T")
    assert is_test_version("2.5.0.T261217")
    assert not is_test_version("2.5.0")
    assert validate_build_version(" 2.5.0.202612170105T ") == "2.5.0.202612170105T"
    for invalid in ("", "2.5", "2.5.0-beta", "2.5.0\nInjected=1"):
        with pytest.raises(ValueError):
            validate_build_version(invalid)


def test_frozen_runtime_hook_overrides_version_only_when_frozen():
    code = """
import importlib, sys
sys._nte_build_version = "2.5.0.202612170105T"
import src.app.version as mod
assert mod.__version__ == mod._BASE_VERSION
sys.frozen = True
importlib.reload(mod)
assert mod.__version__ == "2.5.0.202612170105T"
assert mod.__package_version__ == "2.5.0.dev202612170105"
print("FROZEN_OVERRIDE_OK")
"""
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "FROZEN_OVERRIDE_OK" in result.stdout


def test_resolve_build_version_cli_and_interactive_modes(tmp_path, monkeypatch):
    fixed = datetime(2026, 12, 17, 1, 5)
    monkeypatch.delenv("APP_VERSION", raising=False)

    # 非交互默认正式版，不调用 input。
    forbidden_input = Mock(side_effect=AssertionError("unexpected prompt"))
    default_non_interactive = resolve_build_version(
        base_version="2.5.0", interactive=False, now=fixed, input_fn=forbidden_input,
    )
    assert default_non_interactive.version == "2.5.0" and not default_non_interactive.is_override

    # --test-build 自动生成分钟级测试版本。
    test_auto = resolve_build_version(
        base_version="2.5.0", test_build=True, interactive=True, now=fixed, input_fn=forbidden_input,
    )
    assert test_auto.version == "2.5.0.202612170105T" and test_auto.is_override and test_auto.source == "test_build"

    # --release 跳过交互，直接正式版。
    release_explicit = resolve_build_version(
        base_version="2.5.0", release=True, interactive=True, now=fixed, input_fn=forbidden_input,
    )
    assert release_explicit.version == "2.5.0" and not release_explicit.is_override

    # 交互选择：回车选 1（正式版）、选 2（测试版）、选 3（非法输入后重试自定义版本）。
    pick_default = resolve_build_version(
        base_version="2.5.0", interactive=True, now=fixed, input_fn=lambda _p: "",
    )
    assert pick_default.version == "2.5.0" and pick_default.source == "interactive"

    pick_test = resolve_build_version(
        base_version="2.5.0", interactive=True, now=fixed, input_fn=lambda _p: "2",
    )
    assert pick_test.version == "2.5.0.202612170105T" and pick_test.is_override

    answers = iter(["9", "3", "bad-version", "2.5.0.20261217T"])
    pick_custom = resolve_build_version(
        base_version="2.5.0", interactive=True, now=fixed, input_fn=lambda _p: next(answers),
    )
    assert pick_custom.version == "2.5.0.20261217T" and pick_custom.is_override

    # 复用已有 onedir receipt 时：--test-build 沿用已有测试版本，拒绝正式版 receipt。
    receipt = tmp_path / "onedir-files.json"
    receipt.write_text(json.dumps({"version": "2.5.0.202612162359T"}), encoding="utf-8")
    reused = resolve_build_version(
        base_version="2.5.0", test_build=True, receipt_path=receipt,
        reuse_existing=True, require_receipt_for_test_reuse=True, now=fixed,
    )
    assert reused.version == "2.5.0.202612162359T" and reused.source == "receipt"
    interactive_reuse = resolve_build_version(
        base_version="2.5.0", receipt_path=receipt, reuse_existing=True,
        interactive=True, now=fixed, input_fn=lambda _p: "",
    )
    assert interactive_reuse.version == "2.5.0.202612162359T"

    receipt.write_text(json.dumps({"version": "2.5.0"}), encoding="utf-8")
    with pytest.raises(ValueError, match="build_exe.py --test-build"):
        resolve_build_version(
            base_version="2.5.0", test_build=True, receipt_path=receipt,
            reuse_existing=True, require_receipt_for_test_reuse=True, now=fixed,
        )


def test_build_exe_test_build_injects_runtime_hook_without_modifying_source(executable_inputs, monkeypatch):  # noqa: F811
    build, root, _support = executable_inputs
    version_file = ROOT / "src" / "app" / "version.py"
    source_before = version_file.read_bytes()

    class BuildIntercepted(Exception):
        pass

    compiler = Mock(side_effect=BuildIntercepted)
    monkeypatch.setattr(build.PyInstaller.__main__, "run", compiler)
    monkeypatch.setattr(sys, "argv", [str(ROOT / "build_exe.py"), "--version", "2.5.0.202612170105T"])
    with pytest.raises(BuildIntercepted):
        build.main()

    args = compiler.call_args.args[0]
    expected_hook = root / "build" / "version-hook" / "set_build_version.py"
    assert f"--runtime-hook={expected_hook}" in args
    assert "2.5.0.202612170105T" in expected_hook.read_text(encoding="utf-8")
    assert version_file.read_bytes() == source_before


def test_build_installer_test_build_forwards_version_to_exe_and_iss(tmp_path, monkeypatch):
    build = build_installer
    source = tmp_path / "source"
    source.mkdir()
    output = source / "build/test-out"
    output_fields = (
        "OUTPUT_ROOT", "DIST_APP", "APP_EXE", "APP_INTERNAL", "APP_NTE_CORE",
        "APP_ANALYSIS_CORE", "APP_ANALYSIS_CORE_MANIFEST", "APP_USER_SCHEMA", "APP_STATIC_DATABASE",
        "APP_STATIC_MANIFEST", "APP_SHARED_DATABASE_SEED", "APP_SHAPE_BONUS_BASELINE",
        "INSTALLER_DIR", "OUTPUT_DIR", "INSTALL_STAGE_INTERNAL", "ISS_PATH",
    )
    for name in output_fields:
        monkeypatch.setattr(build, name, getattr(build, name))
    monkeypatch.setattr(build, "ROOT", source)
    icon = source / "assets/app_icon.ico"
    icon.parent.mkdir()
    icon.write_bytes(b"synthetic icon")
    monkeypatch.setattr(build, "APP_ICON", icon)
    monkeypatch.setattr(build, "_read_app_version", lambda: "2.5.0")
    runner = Mock()
    monkeypatch.setattr(build, "_run", runner)
    monkeypatch.setattr(build, "_app_process_running", Mock(return_value=False))
    monkeypatch.setattr(build, "_validate_app_bundle", Mock())
    monkeypatch.setattr(build, "prepare_installer_asset_stage", Mock(return_value=[]))
    monkeypatch.setattr(build, "source_component_manifest", Mock(return_value=source / "third_party/m.json"))
    monkeypatch.setattr(build, "validate_packaged_component_bundle", Mock())
    monkeypatch.setattr(build, "validate_packaged_ocr_models", Mock())
    monkeypatch.setattr(build, "inspect_game_component_bundle", Mock(return_value=SimpleNamespace(layout="synthetic")))
    monkeypatch.setattr(build, "_find_vigem_installer", Mock(return_value=(source / "v.exe", True)))
    monkeypatch.setattr(
        sys, "argv",
        ["build_installer.py", "--generate-only", "--output-root", str(output), "--version", "2.5.0.202612170105T"],
    )

    assert build.main() == 0
    runner.assert_called_once_with([
        sys.executable, str(source / "build_exe.py"),
        "--output-root", str(output), "--version", "2.5.0.202612170105T",
    ])
    iss_text = build.ISS_PATH.read_text(encoding="utf-8-sig")
    assert '#define MyAppVersion "2.5.0.202612170105T"' in iss_text
    assert "VersionInfoVersion=2.5.0.0" in iss_text


def test_build_portable_test_build_reuses_test_receipt_version(tmp_path, monkeypatch):
    root, _, _ = native_source(tmp_path)
    prepared = prepare(root)
    app = tmp_path / "dist/NTE_Drive_Calc"
    shutil_target = app / "_internal"
    import shutil
    shutil.copytree(prepared.resource_root, shutil_target)
    add_app_requirements(app / "NTE_Drive_Calc.exe", shutil_target)
    monkeypatch.setattr(common, "validate_packaged_ocr_models", lambda _path: None)
    test_version = "2.5.0.202612170105T"
    receipt = tmp_path / "onedir-files.json"
    write_onedir_receipt(app, receipt, version=test_version)

    output_root = root / "build/test-portable"
    monkeypatch.setattr(build_portable, "ROOT", root)
    monkeypatch.setattr(build_portable, "__version__", "2.5.0")
    assert build_portable.main([
        "--output-root", str(output_root),
        "--app-dir", str(app),
        "--input-receipt", str(receipt),
        "--test-build",
    ]) == 0
    zips = list((output_root / "dist/portable").glob(f"NTE_Drive_Calc_Portable_{test_version}_*.zip"))
    assert len(zips) == 1
    verify_onedir_receipt(app, receipt, version=test_version)


def test_write_version_runtime_hook_validates_target(tmp_path):
    root = tmp_path / "repo"
    build_dir = root / "build"
    build_dir.mkdir(parents=True)
    hook = write_version_runtime_hook(root, build_dir, "2.5.0.202612170105T")
    assert hook == build_dir / "version-hook" / "set_build_version.py"
    assert "sys._nte_build_version = '2.5.0.202612170105T'" in hook.read_text(encoding="utf-8")


def test_can_prompt_interactively_supports_pycharm_console_and_respects_automation(monkeypatch):
    fake_pipe = SimpleNamespace(closed=False, isatty=lambda: False)
    monkeypatch.setattr(sys, "stdin", fake_pipe)
    for var in ("CI", "PYTEST_CURRENT_TEST", "NTE_BUILD_NONINTERACTIVE", "NTE_TESTING", "PYCHARM_HOSTED"):
        monkeypatch.delenv(var, raising=False)
    assert not can_prompt_interactively()

    monkeypatch.setenv("PYCHARM_HOSTED", "1")
    assert can_prompt_interactively()

    monkeypatch.setenv("NTE_BUILD_NONINTERACTIVE", "1")
    assert not can_prompt_interactively()

    monkeypatch.delenv("NTE_BUILD_NONINTERACTIVE")
    monkeypatch.setenv("NTE_TESTING", "1")
    assert not can_prompt_interactively()
