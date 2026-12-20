# 四件交付只用合成文件；验证两种部署路径与旧件隔离，不运行任何 DLL。
import json
from pathlib import Path

import pytest

from src.integrations.components import native_plugin_bundle as nb
from src.integrations.components.inspection import inspect_deployed_native_plugin
from src.integrations.components.loader_workspace import inspect_native_loader_workspace
from src.integrations.components.native_files import NativeComponentExistingSetUnverified
from tests.plugins.test_calc_private_manifest import _deploy
from tests.plugins.test_native_performance_control import config_payload, performance_session
from tests.plugins.test_native_plugin_bundle import make_bundle, write_manifest
from tests.plugins.test_shared_market_offer import _sha


@pytest.fixture
def toolkit(tmp_path):
    root, p = make_bundle(tmp_path)
    p.update(layout=nb.SPLIT_PLUGIN_LAYOUT, plugin_policy=nb.TOOLKIT_POLICY)
    p["capabilities"].extend(["hud.configure.v1", "performance.overlay.v1", "calc.quick_wheel.v2"])
    roles = p["roles"]
    old = roles["capture_plugin"]
    for key in ("files", "file_sizes"):
        del p[key][old]
    (root / old).unlink()

    def add(role, name, data):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        roles[role] = name
        p["files"][name] = _sha(path)
        p["file_sizes"][name] = len(data)
        return {"size": len(data), "sha256": _sha(path)}

    # 最小 x64 DLL 头和一个空节，不含版本资源，也不执行。
    image = bytearray(64 + 24 + 112 + 40)
    image[:2] = b"MZ"
    image[60] = 64
    image[64:71] = b"PE\0\0\x64\x86\x01"
    image[84] = 112
    image[87:90] = b"\x20\x0b\x02"
    members, binaries = {}, {}
    for role, name in nb.TOOLKIT_PATHS.items():
        facts = members[name] = add(role, "native/" + name, bytes(image) + role.encode())
        binaries[Path(name).name] = dict(
            sha256=facts["sha256"], functions=1, packed=role != "host",
            receipt_sha256="e" * 64, original_sha256="f" * 64,
            profile={"name": "selected-functions-v1", "options": ["StripDebugInfo"] + ([] if role == "host" else ["Pack"])})
    p["protection"] = dict(tool="VMProtect", policy_sha256="e" * 64, binaries=binaries)
    meta = dict(layout=p["layout"], sourceTreeSha256=p["input_digests"]["capture"],
                sourceCommit=p["source_commits"]["capture"], configuration="Release",
                pluginPolicy=p["plugin_policy"], protection=p["protection"], files=members,
                noticeSha256=p["files"][roles["capture_source"]], licenseSha256=p["files"][roles["capture_license"]])
    add(nb.TOOLKIT_ROLE, "licenses/native-capture/capture-component.json", json.dumps(meta).encode())
    write_manifest(root, p)
    assert nb.inspect_native_plugin_bundle(root).ready
    return root, p


@pytest.mark.parametrize("mode", ["d3d12", "loader"])
def test_toolkit_delivery(tmp_path, toolkit, mode):
    root, _ = toolkit
    dest = tmp_path / mode
    dest.mkdir()

    def valid():
        if mode == "loader":
            return inspect_native_loader_workspace(application_root=root, workspace_path=dest).files_compatible
        return inspect_deployed_native_plugin(application_root=root, game_executable_path=dest / "HTGame.exe").runtime_files_compatible

    _deploy(mode, root, dest)
    assert valid()
    names = {*nb.TOOLKIT_PATHS.values()}
    assert {n.relative_to(dest).as_posix() for n in dest.rglob("*") if n.is_file() and n.name not in {"HTGame.exe", ".nte-proxy.lock"}} == names
    before = {n: (dest / n).stat().st_mtime_ns for n in names}
    _deploy(mode, root, dest)
    assert before == {n: (dest / n).stat().st_mtime_ns for n in names}
    member = dest / nb.TOOLKIT_PATHS["user_plugin"]
    member.unlink()
    assert not valid()
    _deploy(mode, root, dest)
    assert valid()
    old = dest / "plugins/NTE_PluginHUD.dll"
    old.write_bytes(b"unknown")
    assert not valid()
    with pytest.raises(NativeComponentExistingSetUnverified):
        _deploy(mode, root, dest)
    assert old.read_bytes() == b"unknown"
    old.unlink()
    member.write_bytes(b"corrupt")
    assert not valid()
    with pytest.raises(NativeComponentExistingSetUnverified):
        _deploy(mode, root, dest)
    assert member.read_bytes() == b"corrupt"


@pytest.mark.parametrize("failure", ["mixed", "mixed_catalog", "missing", "trace", "proof", "tampered"])
def test_toolkit_rejects_invalid_delivery(toolkit, failure):
    root, p = toolkit
    roles = p["roles"]
    if failure == "mixed":
        roles["hud_plugin"] = roles["capture_plugin"]
    elif failure == "mixed_catalog":
        roles["shared_manifest"] = roles["capture_plugin"]
    elif failure == "missing":
        del roles["training_plugin"]
    elif failure == "trace":
        p["capabilities"].append("performance.trace.v1")
    elif failure == "proof":
        p["protection"]["binaries"]["d3d12.dll"]["functions"] = 0
    else:
        (root / roles["capture_plugin"]).write_bytes(b"other")
    write_manifest(root, p)
    assert not nb.inspect_native_plugin_bundle(root).ready


def test_frame_overlay_does_not_claim_trace_or_connect_to_query():
    session, client, state, starts, _ = performance_session()
    assert session.supports_performance_trace() is None and not starts
    client.hello_result["capabilities"].remove("native_performance_trace_v1")
    try:
        result = session.configure_performance(config_payload(), state["key"])
        assert result["cost_us"] is None and result["cost_complete"] is False
        assert session.supports_performance_trace() is False
        with pytest.raises(NotImplementedError):
            session.control_performance_trace({"action": "start", "trace_id": "test", "services": 1}, state["key"])
        assert all(method != "native.performance.trace" for method, _ in client.calls)
        state["key"] = ("account-a", 2)
        assert session.supports_performance_trace() is None
    finally:
        session.close()

@pytest.mark.parametrize("background", [False, True])
def test_cleanup_only_external_sidecars(tmp_path, toolkit, background):
    from src.integrations.components.native_files import cleanup_manual_native_plugin, cleanup_native_plugin

    root, _ = toolkit
    game = tmp_path / "metadata-only"
    game.mkdir()
    exe = game / "HTGame.exe"
    exe.touch()
    files = {name: name.encode() for name in (
        ".nte-proxy.json", ".nte-proxy.lock", ".nte-shared-market.json", "user-config.json",
    )}
    for name, data in files.items():
        (game / name).write_bytes(data)
    args = dict(game_executable_path=exe, managed_files={"d3d12.dll": "a" * 64}, game_running=lambda: False)
    cleanup = cleanup_native_plugin if background else cleanup_manual_native_plugin
    if not background:
        args["application_root"] = root
    marker = game / ".nte-shared-switch"
    marker.touch()
    assert cleanup(**args).status == "conflict"
    assert marker.exists()
    marker.unlink()
    assert cleanup(**args).status == "cleaned"
    assert all((game / name).read_bytes() == data for name, data in files.items())


def test_cleanup_preserves_external_catalog_and_lock(tmp_path, toolkit):
    from src.integrations.components.native_files import cleanup_manual_native_plugin

    root, _ = toolkit
    game = tmp_path / "sidecars"
    game.mkdir()
    _deploy("d3d12", root, game)
    files = (".nte-shared-market.json", ".nte-proxy.lock", "plugins/user-config.json")
    for name in files:
        (game / name).write_bytes(b"keep")
    result = cleanup_manual_native_plugin(application_root=root, game_executable_path=game / "HTGame.exe",
                                          managed_files={}, game_running=lambda: False)
    assert result.status == "cleaned"
    assert all((game / name).read_bytes() == b"keep" for name in files)
    assert not any((game / name).exists() for name in nb.TOOLKIT_PATHS.values())


@pytest.mark.parametrize("layout", ["legacy", "native-capture-v1"])
def test_cleanup_removes_verified_shared_dlls_while_preserving_dps_files(tmp_path, monkeypatch, toolkit, layout):
    from tests.plugins.test_native_plugin_runtime import setup_runtime

    root, _ = toolkit
    rt_dir = tmp_path / "rt"
    rt_dir.mkdir()
    runtime, policy, exe, _ = setup_runtime(rt_dir, monkeypatch, deployed=False)
    runtime.root = root
    game = exe.parent
    _deploy("d3d12", root, game)
    receipt = game / ".nte-proxy.json"
    receipt.write_bytes(b"external-receipt")
    other_plugin = game / "plugins/NTE_PluginOther.dll"
    other_config = game / "plugins/user-config.json"
    other_plugin.write_bytes(b"other-dps-plugin")
    other_config.write_bytes(b"user-cfg")
    (game / ".nte-shared-market.json").write_bytes(b"old")
    policy.update_deployment(dict(loading_method="native-capture", deployment_layout=layout,
                                  game_executable=str(exe)))
    policy.set_paused(True)
    policy.set_cleanup_pending(True)
    runtime.cleanup(allow_unrecorded_legacy_workspace=True)
    assert not policy.settings.pending_cleanup
    assert not any((game / name).exists() for name in nb.TOOLKIT_PATHS.values())
    assert receipt.read_bytes() == b"external-receipt"
    assert other_plugin.read_bytes() == b"other-dps-plugin"
    assert other_config.read_bytes() == b"user-cfg"
    assert (game / ".nte-shared-market.json").read_bytes() == b"old"


def test_manual_cleanup_with_dps_receipt_cleans_known_shared_and_guards_unknown(tmp_path, toolkit):
    from src.integrations.components.native_files import cleanup_manual_native_plugin

    root, _ = toolkit
    game = tmp_path / "manual-game"
    game.mkdir()
    _deploy("d3d12", root, game)
    receipt = game / ".nte-proxy.json"
    receipt.write_bytes(b"external")
    other_plugin = game / "plugins/NTE_PluginOther.dll"
    other_plugin.write_bytes(b"other-dps-plugin")
    args = dict(application_root=root, game_executable_path=game / "HTGame.exe",
                managed_files={}, game_running=lambda: False)
    result = cleanup_manual_native_plugin(**args)
    assert result.status == "cleaned"
    assert not any((game / name).exists() for name in nb.TOOLKIT_PATHS.values())
    assert receipt.read_bytes() == b"external"
    assert other_plugin.read_bytes() == b"other-dps-plugin"

    # 存在未知构建时仍拒绝删除并保留现场。
    (game / "d3d12.dll").write_bytes(b"unknown-host")
    conflict = cleanup_manual_native_plugin(**args)
    assert conflict.status == "conflict"
    assert (game / "d3d12.dll").read_bytes() == b"unknown-host"
    assert receipt.read_bytes() == b"external"


def test_background_cleanup_cleans_recorded_shared_and_preserves_dps_sidecars(tmp_path, toolkit):
    from src.integrations.components.native_files import cleanup_native_plugin

    root, _ = toolkit
    game = tmp_path / "shared-game"
    game.mkdir()
    _deploy("d3d12", root, game)
    receipt = game / ".nte-proxy.json"
    receipt.write_bytes(b"external")
    other_plugin = game / "plugins/NTE_PluginOther.dll"
    other_plugin.write_bytes(b"other-dps-plugin")
    managed = {name: _sha(game / name) for name in nb.TOOLKIT_PATHS.values()}
    # 摘要不匹配时仍保留现场。
    mismatch = cleanup_native_plugin(
        game_executable_path=game / "HTGame.exe",
        managed_files={**managed, "d3d12.dll": "b" * 64}, game_running=lambda: False,
    )
    assert mismatch.status == "conflict"
    assert all((game / name).exists() for name in nb.TOOLKIT_PATHS.values())
    # 摘要匹配时移除四共用件，保留 DPS 回执与其他插件。
    cleaned = cleanup_native_plugin(
        game_executable_path=game / "HTGame.exe",
        managed_files=managed, game_running=lambda: False,
    )
    assert cleaned.status == "cleaned"
    assert not any((game / name).exists() for name in nb.TOOLKIT_PATHS.values())
    assert receipt.read_bytes() == b"external"
    assert other_plugin.read_bytes() == b"other-dps-plugin"


@pytest.mark.parametrize("role", list(nb.TOOLKIT_PATHS))
@pytest.mark.parametrize("case", ["exact", "unknown", "known", "managed"])
def test_peer_digest_and_receipt(tmp_path, toolkit, role, case):
    from src.integrations.components.shared_catalog_discovery import prepare_shared_proxy_update

    root, payload = toolkit
    game = tmp_path / "peer"
    game.mkdir()
    _deploy("d3d12", root, game)
    name = nb.TOOLKIT_PATHS[role]
    member = game / name
    receipt = game / ".nte-proxy.json"
    if case != "known":
        receipt.write_bytes(b"external")
    if case != "exact":
        member.write_bytes(b"peer")
    if case in ("known", "managed"):
        payload["upgrade_from"] = {name: [_sha(member)]}
        write_manifest(root, payload)
    extra_plugin = game / "plugins/NTE_PluginOther.dll"
    extra_config = game / "plugins/user-config.json"
    extra_plugin.write_bytes(b"other-dps-plugin")
    extra_config.write_bytes(b"user-cfg")
    bundle = nb.inspect_native_plugin_bundle(root)
    assert bundle.ready
    before = member.read_bytes()
    if case == "unknown":
        with pytest.raises(ValueError):
            prepare_shared_proxy_update(root, game, bundle, prefer_packaged_upgrade=True)
        with pytest.raises(NativeComponentExistingSetUnverified):
            _deploy("d3d12", root, game)
    else:
        plan = prepare_shared_proxy_update(root, game, bundle)
        expect_upgrade = case in ("known", "managed")
        assert plan.changes_files == plan.waits_for_version_confirmation == expect_upgrade
        assert plan.pending_dlls == ({name} if expect_upgrade else set())
    workspace = inspect_native_loader_workspace(application_root=root, workspace_path=game, bundle_inspection=bundle)
    inspection = inspect_deployed_native_plugin(
        application_root=root, game_executable_path=game / "HTGame.exe", bundle_inspection=bundle,
    )
    assert workspace.files_compatible == inspection.runtime_files_compatible == (case == "exact")
    assert member.read_bytes() == before
    if case in ("known", "managed"):
        _deploy("d3d12", root, game)
        assert _sha(member) == bundle.files[bundle.roles[role]]
    if case != "known":
        assert receipt.read_bytes() == b"external"
    assert extra_plugin.read_bytes() == b"other-dps-plugin"
    assert extra_config.read_bytes() == b"user-cfg"


def test_background_cleanup_preserves_unreceipted_replacement(tmp_path, toolkit):
    from src.integrations.components.native_files import cleanup_native_plugin

    root, _ = toolkit
    game = tmp_path / "updated"
    game.mkdir()
    _deploy("d3d12", root, game)
    managed = {name: _sha(game / name) for name in nb.TOOLKIT_PATHS.values()}
    (game / nb.TOOLKIT_PATHS["training_plugin"]).write_bytes(b"changed")
    before = {name: _sha(game / name) for name in managed}
    result = cleanup_native_plugin(game_executable_path=game / "HTGame.exe",
                                   managed_files=managed, game_running=lambda: False)
    assert result.status == "conflict"
    assert {name: _sha(game / name) for name in managed} == before


def test_d3d_manual_preserves_unknown_host_before_writing_plugins(tmp_path, toolkit):
    from src.integrations.components.native_files import deploy_native_plugin

    root, _ = toolkit
    game = tmp_path / "game"
    game.mkdir()
    executable = game / "HTGame.exe"
    executable.touch()
    host = game / "d3d12.dll"
    host.write_bytes(b"third party proxy")
    with pytest.raises(NativeComponentExistingSetUnverified):
        deploy_native_plugin(application_root=root, game_executable_path=executable,
                             operation_guard=lambda _: None, game_running=lambda: False,
                             cleanup_legacy_proxy=True, prefer_packaged_upgrade=True)
    assert host.read_bytes() == b"third party proxy"
    assert not (game / "plugins").exists()


def test_d3d_rechecks_game_before_writing(tmp_path, toolkit, monkeypatch):
    from src.integrations.components.native_files import NativeComponentGameExitRequired, deploy_native_plugin
    from src.integrations.game_runtime.game_process_watcher import WindowsGameProcessBackend

    root, _ = toolkit
    game = tmp_path / "game"
    game.mkdir()
    executable = game / "HTGame.exe"
    executable.touch()
    snapshots = iter(([], [123]))
    monkeypatch.setattr(WindowsGameProcessBackend, "__init__", lambda _: None)
    monkeypatch.setattr(WindowsGameProcessBackend, "game_pids", lambda _: next(snapshots, [123]))
    with pytest.raises(NativeComponentGameExitRequired):
        deploy_native_plugin(application_root=root, game_executable_path=executable,
                             operation_guard=lambda _: None, prefer_packaged_upgrade=True)
    assert not (game / "d3d12.dll").exists()
    assert not (game / "plugins").exists()


def test_large_toolkit_checks_every_member_on_each_start(toolkit):
    root, payload = toolkit
    for i in range(40):
        name = f"support/{i}.txt"
        file = root / name
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(b"ok")
        payload["files"][name] = _sha(file)
        payload["file_sizes"][name] = 2
    write_manifest(root, payload)
    core, expected = nb.resolve_native_session_bundle(root)
    assert core == root / payload["roles"]["core"]
    assert expected == frozenset(payload["capabilities"])
    (root / "support/39.txt").write_bytes(b"no")
    (root / "support/7.txt").unlink()
    report = nb.inspect_native_plugin_bundle(root)
    assert not report.ready and len(report.issues) == 2
    assert "support/7.txt" in report.issues[0] and "support/39.txt" in report.issues[1]
    with pytest.raises(ValueError):
        nb.resolve_native_session_bundle(root)


@pytest.mark.parametrize("case", ["wrong_machine", "truncated"])
def test_bad_dll_structure(toolkit, case):
    root, payload = toolkit
    path = root / payload["roles"]["host"]
    data = bytearray(path.read_bytes())
    data[68] = 0
    if case == "truncated":
        data[68] = 0x64
        del data[200:]
    path.write_bytes(data)
    with pytest.raises(ValueError, match="truncated section|not an x64 DLL"):
        nb._validate_x64_dll(path)


def test_shipped_toolkit_matches_release_inputs():
    from tools.release.native_component_bundle_build import native_component_build_inputs

    root = Path(__file__).resolve().parents[2]
    bundle = nb.inspect_native_plugin_bundle(root)
    assert bundle.ready and nb.TOOLKIT_ROLE in bundle.roles
    profile = json.loads((root / bundle.roles[nb.TOOLKIT_ROLE]).read_text(encoding="utf-8"))
    assert profile["buildProperties"]["NteCalcDefaults"] is True
    for role in nb.TOOLKIT_PATHS:
        source = bundle.roles[role]
        assert _sha(root / source) == bundle.files[source]
        assert (root / source).stat().st_size == bundle.file_sizes[source]
    assert native_component_build_inputs(root)
