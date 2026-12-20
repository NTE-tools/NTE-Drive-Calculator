# 覆盖旧组件升级证据与首次安装不误报的公共行为。
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from src.integrations.components.shared_catalog_discovery import SHARED_CATALOG_NAME
from src.services.components.upgrade_guide import inspect_upgrade_evidence
from tests.plugins.test_shared_market_offer import _calc_envelope, _sha, private_signer as private_signer, shared_rows
from tests.plugins.test_toolkit_four_delivery import toolkit as toolkit
from tests.plugins.test_calc_private_manifest import private_delivery as private_delivery, _deploy


def _game(tmp_path):
    executable = tmp_path / "HTGame.exe"
    executable.write_bytes(b"fixture")
    return executable


@pytest.mark.parametrize("configured", ["old", "new"])
def test_upgrade_follows_hd_move_without_transferring_ownership(tmp_path, monkeypatch, configured):
    from src.integrations.components.environment import GAME_EXECUTABLE_WITHIN_INSTALL_PATH as tail
    from src.services.components import upgrade_guide as guide

    install = tmp_path / "Neverness To Everness"
    old, new = install / tail, install / "hd" / tail
    new.parent.mkdir(parents=True)
    new.write_bytes(b"game")
    record = dict(game_executable=str(old), deployment_layout="native-capture-v1",
                  managed_files={"d3d12.dll": "old"})
    args = dict(application_root=tmp_path, game_path=str(new if configured == "new" else old), deployment=record)
    inspected = []
    monkeypatch.setattr(guide, "inspect_native_plugin_bundle", lambda _: SimpleNamespace(ready=False))
    monkeypatch.setattr(guide, "shared_version_upgrade_pending", lambda *_: False)

    def inspect(**kwargs):
        inspected.append(kwargs["game_executable_path"])
        assert not kwargs["deployment_record"]
        return SimpleNamespace(files_compatible=(new.parent / "d3d12.dll").is_file())

    monkeypatch.setattr(guide, "inspect_deployed_native_plugin", inspect)
    assert guide.inspect_upgrade_evidence(**args).kind == "relocated"
    (new.parent / "d3d12.dll").write_bytes(b"host")
    assert guide.inspect_upgrade_evidence(**args).kind == "ready"
    assert inspected[-1] == new
    assert record["game_executable"] == str(old)
    assert record["managed_files"] == {"d3d12.dll": "old"}

    args["game_path"] = str(tmp_path / "other" / tail)
    assert guide.inspect_upgrade_evidence(**args).kind == "path_unknown"
    args["game_path"] = str(new)
    record.update(loading_method="loader", native_workspace_root="workspace")
    loader = SimpleNamespace(inspect_native_workspace=lambda: SimpleNamespace(files_compatible=True))
    assert guide.inspect_upgrade_evidence(**args, loader=loader).kind == "ready"


def test_fresh_install_has_no_upgrade_prompt(tmp_path):
    executable = _game(tmp_path)
    result = inspect_upgrade_evidence(
        application_root=tmp_path, game_path=str(executable), deployment={},
    )
    assert result.kind == "none"
    assert not result.requires_attention


def test_legacy_proxy_is_upgrade_evidence(tmp_path, monkeypatch):
    executable = _game(tmp_path)
    (tmp_path / "dwmapi.dll").write_bytes(b"old")
    monkeypatch.setattr(
        "src.services.components.upgrade_guide.mod_workspace_registry_snapshot",
        lambda: (False, None),
    )
    result = inspect_upgrade_evidence(
        application_root=tmp_path, game_path=str(executable), deployment={},
    )
    assert result.kind == "legacy"
    assert result.requires_attention


def test_mismatched_current_component_needs_update(tmp_path, monkeypatch):
    executable = _game(tmp_path)
    monkeypatch.setattr(
        "src.services.components.upgrade_guide.inspect_deployed_native_plugin",
        lambda **_kwargs: SimpleNamespace(files_compatible=False),
    )
    result = inspect_upgrade_evidence(
        application_root=tmp_path, game_path=str(executable),
        deployment={"deployment_layout": "native-capture-v1", "managed_files": {"d3d12.dll": "sha"}},
    )
    assert result.kind == "update"


def test_matching_component_requires_business_verification(tmp_path, monkeypatch):
    executable = _game(tmp_path)
    monkeypatch.setattr(
        "src.services.components.upgrade_guide.inspect_deployed_native_plugin",
        lambda **_kwargs: SimpleNamespace(files_compatible=True),
    )
    result = inspect_upgrade_evidence(
        application_root=tmp_path, game_path=str(executable),
        deployment={"deployment_layout": "native-capture-v1", "managed_files": {"d3d12.dll": "sha"}},
    )
    assert result.kind == "ready"
    assert "连接" in result.detail


@pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher verification uses Windows CNG')
@pytest.mark.parametrize('case,expected', [('compatible', 'ready'), ('missing_capability', 'update'),
                                          ('tampered', 'update'), ('bad_signature', 'update')])
def test_startup_reuses_compatible_shared_host_instead_of_prompting_for_a_different_hash(
    private_delivery, tmp_path, case, expected,
):
    application, bundle, claims, _, _, _ = private_delivery
    game = tmp_path / 'installed'
    game.mkdir()
    _deploy('d3d12', application, game)
    executable = _game(game)
    host = game / 'd3d12.dll'
    host.write_bytes(host.read_bytes() + b'compatible host')
    claims['members']['d3d12.dll'] = {'size': host.stat().st_size, 'sha256': _sha(host)}
    if case == 'missing_capability':
        claims['capture_capabilities'].pop()
    proof = shared_rows(claims)
    if case == 'bad_signature':
        proof['components'][0]['signature'] = 'obsolete'
    (game / SHARED_CATALOG_NAME).write_bytes(_calc_envelope(proof))
    if case == 'tampered':
        host.write_bytes(b'changed after signing')
    result = inspect_upgrade_evidence(application_root=application, game_path=str(executable), deployment={})
    assert result.kind == expected
    assert result.requires_attention is (expected == 'update')


@pytest.mark.parametrize("case", ["match", "missing", "old", "unknown", "mixed", "pending", "legacy"])
def test_loader_upgrade_defers_only_for_exact_game_toolkit(tmp_path, toolkit, case, monkeypatch):
    # 仅测试本例的工作区，不能读取开发机当前的 Loader 登记。
    monkeypatch.setattr("src.services.components.upgrade_guide.mod_workspace_registry_snapshot",
                        lambda: (False, None))
    from src.integrations.components import native_plugin_bundle as nb
    from src.services.components.loader_service import ModPluginLoadingService
    from tests.plugins.test_native_plugin_bundle import write_manifest

    root, payload = toolkit
    game = tmp_path / "game"
    workspace = tmp_path / "loader"
    game.mkdir()
    workspace.mkdir()
    _deploy("d3d12", root, game)
    _deploy("loader", root, workspace)
    path = str(game / "HTGame.exe")
    host = game / "d3d12.dll"
    old = workspace / host.name
    old.write_bytes(b"previous")
    payload["upgrade_from"] = {host.name: [_sha(old)]}
    write_manifest(root, payload)
    loader = ModPluginLoadingService(application_root=root, native_workspace_path=workspace)
    if case == "missing":
        (game / nb.TOOLKIT_PATHS["user_plugin"]).unlink()
    elif case in {"old", "unknown"}:
        host.write_bytes(b"previous" if case == "old" else b"foreign")
    elif case == "mixed":
        (game / "plugins/NTE_PluginHUD.dll").write_bytes(b"legacy")
    elif case == "pending":
        (game / ".nte-shared-switch").touch()
    elif case == "legacy":
        (game / "dwmapi.dll").write_bytes(b"legacy")
    else:
        (game / ".nte-proxy.json").write_bytes(b"external")

    def check(method):
        return inspect_upgrade_evidence(
            application_root=root, game_path=path, loader=loader,
            deployment=dict(loading_method=method, game_executable=path,
                            deployment_layout=nb.SPLIT_PLUGIN_LAYOUT, native_workspace_root=str(workspace)),
        )

    evidence = check("loader")
    if case == "match":
        assert not evidence.requires_attention and evidence.kind != "ready"
        assert check("native-capture").kind == "ready"
        assert not check("loader").requires_attention
        assert not loader.inspect_native_workspace().files_compatible
    elif case == "legacy":
        assert evidence.kind == "legacy"
    else:
        assert evidence.kind == "signed_version_update"
        if case == "old":
            assert check("native-capture").kind == "signed_version_update"
    assert old.read_bytes() == b"previous"


def test_dps_receipt_allows_known_toolkit_upgrade_and_guards_unknown_builds(tmp_path, toolkit):
    from src.integrations.components import native_plugin_bundle as nb
    from tests.plugins.test_native_plugin_bundle import write_manifest

    root, payload = toolkit
    game = tmp_path / "dps-game"
    game.mkdir()
    _deploy("d3d12", root, game)
    combat = game / nb.TOOLKIT_PATHS["capture_plugin"]
    combat.write_bytes(b"older-dps-combat")
    payload["upgrade_from"] = {nb.TOOLKIT_PATHS["capture_plugin"]: [_sha(combat)]}
    write_manifest(root, payload)
    (game / ".nte-proxy.json").write_bytes(b"external")
    path = str(game / "HTGame.exe")
    deployment = {"loading_method": "native-capture", "deployment_layout": nb.SPLIT_PLUGIN_LAYOUT,
                  "game_executable": path}

    # 存在 DPS 回执时，已登记在 upgrade_from 的旧版四组件允许原地升级。
    known_result = inspect_upgrade_evidence(application_root=root, game_path=path, deployment=deployment)
    assert known_result.kind == "signed_version_update"
    assert known_result.requires_attention

    # 存在 DPS 回执且现场组件为未登记版本时，进入 dps_managed，不导向清理循环。
    combat.write_bytes(b"unknown-dps-combat")
    unknown_result = inspect_upgrade_evidence(application_root=root, game_path=path, deployment=deployment)
    assert unknown_result.kind == "dps_managed"
    assert unknown_result.requires_attention
    assert "DPS" in unknown_result.reason
    assert "Loader" in unknown_result.detail


def test_loader_mode_catches_stale_game_directory_components(tmp_path, toolkit):
    from src.integrations.components import native_plugin_bundle as nb
    from src.services.components.loader_service import ModPluginLoadingService
    from tests.plugins.test_native_plugin_bundle import write_manifest

    root, payload = toolkit
    game = tmp_path / "game"
    workspace = tmp_path / "loader"
    game.mkdir()
    workspace.mkdir()
    _deploy("d3d12", root, game)
    _deploy("loader", root, workspace)
    path = str(game / "HTGame.exe")
    combat = game / nb.TOOLKIT_PATHS["capture_plugin"]
    loader = ModPluginLoadingService(application_root=root, native_workspace_path=workspace)
    loader_dep = {"loading_method": "loader", "deployment_layout": nb.SPLIT_PLUGIN_LAYOUT,
                  "game_executable": path, "native_workspace_root": str(workspace)}

    # 游戏目录与当前包完全匹配时，Loader 模式保持 ready。
    assert inspect_upgrade_evidence(
        application_root=root, game_path=path, deployment=loader_dep, loader=loader,
    ).kind == "ready"

    # 游戏目录残留 upgrade_from 中的旧 Combat DLL 时，即使 Loader 工作区已更新，仍应提示清理升级。
    combat.write_bytes(b"previous-combat")
    payload["upgrade_from"] = {nb.TOOLKIT_PATHS["capture_plugin"]: [_sha(combat)]}
    write_manifest(root, payload)
    stale_result = inspect_upgrade_evidence(
        application_root=root, game_path=path, deployment=loader_dep, loader=loader,
    )
    assert stale_result.kind == "update"
    assert stale_result.requires_attention

    # 尚未生成 native_workspace_root 记录时，游戏目录残留旧插件同样不应被忽略。
    no_ws_dep = {"loading_method": "loader", "game_executable": path}
    assert inspect_upgrade_evidence(
        application_root=root, game_path=path, deployment=no_ws_dep, loader=loader,
    ).kind == "update"

    # 存在 DPS 回执且游戏目录为未登记版本时，Loader 模式应提示 dps_managed 而不是静默 ready。
    (game / ".nte-proxy.json").write_bytes(b"external")
    combat.write_bytes(b"unknown-foreign-combat")
    dps_result = inspect_upgrade_evidence(
        application_root=root, game_path=path, deployment=loader_dep, loader=loader,
    )
    assert dps_result.kind == "dps_managed"
    assert dps_result.requires_attention

    # D3D 模式下即使无部署记录且没有 d3d12.dll，仅残留旧 plugins/NTE_PluginCombat.dll 也能检出。
    (game / ".nte-proxy.json").unlink()
    (game / "d3d12.dll").unlink()
    d3d_leftover = inspect_upgrade_evidence(
        application_root=root, game_path=path, deployment={},
    )
    assert d3d_leftover.kind == "update"
    assert d3d_leftover.requires_attention
