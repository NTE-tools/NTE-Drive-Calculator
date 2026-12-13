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
def toolkit(tmp_path, monkeypatch):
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

    members, binaries = {}, {}
    for role, name in nb.TOOLKIT_PATHS.items():
        facts = members[name] = add(role, "native/" + name, ("fixture:" + role).encode())
        binaries[Path(name).name] = dict(
            sha256=facts["sha256"], functions=1, packed=role != "host",
            receipt_sha256="e" * 64, original_sha256="f" * 64,
            profile={"name": "selected-functions-v1", "options": ["StripDebugInfo"] + ([] if role == "host" else ["Pack"])})
    def resource(path, name):
        for role, relative in nb.TOOLKIT_PATHS.items():
            if name == Path(relative).name and path.read_bytes() == ("fixture:" + role).encode():
                return (6, 1, 3)
        raise ValueError("invalid test component")

    monkeypatch.setattr("src.integrations.components._toolkit_pe.read_version", resource)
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

def test_background_cleanup_preserves_dps_installation(tmp_path, toolkit):
    from src.integrations.components.native_files import cleanup_native_plugin

    root, _ = toolkit
    game = tmp_path / "shared-game"
    game.mkdir()
    _deploy("d3d12", root, game)
    receipt = game / ".nte-proxy.json"
    host = nb.TOOLKIT_PATHS["host"]
    receipt.write_text(json.dumps({"schema": 1, "files": [
        {"path": host, "sha256": list(bytes.fromhex(_sha(game / host)))},
    ]}), encoding="utf-8")
    names = {*nb.TOOLKIT_PATHS.values(), receipt.name}
    before = {name: (game / name).read_bytes() for name in names}
    result = cleanup_native_plugin(
        game_executable_path=game / "HTGame.exe",
        managed_files={host: "b" * 64}, game_running=lambda: False,
    )
    assert result.status == "conflict"
    assert before == {name: (game / name).read_bytes() for name in names}


@pytest.mark.parametrize("version,automatic,explicit", [
    ((6, 1, 1), True, True), ((6, 1, 2), False, True),
    ((6, 1, 3), False, False), ((6, 1, 10), False, False),
])
def test_peer_version_and_receipt(tmp_path, toolkit, monkeypatch, version, automatic, explicit):
    from src.integrations.components import _toolkit_pe
    from src.integrations.components.shared_catalog_discovery import prepare_shared_proxy_update

    root, _ = toolkit
    game = tmp_path / "peer"
    game.mkdir()
    _deploy("d3d12", root, game)
    name = nb.TOOLKIT_PATHS["capture_plugin"]
    (game / name).write_bytes(b"peer")
    receipt = game / ".nte-proxy.json"
    receipt.write_bytes(b"external")
    reader = _toolkit_pe.read_version
    monkeypatch.setattr(_toolkit_pe, "read_version",
                        lambda p, n: version if p == game / name else reader(p, n))
    bundle = nb.inspect_native_plugin_bundle(root)
    plan = prepare_shared_proxy_update(root, game, bundle)
    assert plan.changes_files == plan.waits_for_version_confirmation == automatic
    from src.integrations.components.shared_catalog_discovery import observe_runtime_shared_catalog
    inspection = inspect_deployed_native_plugin(
        application_root=root, game_executable_path=game / "HTGame.exe", bundle_inspection=bundle,
    )
    shared = observe_runtime_shared_catalog(inspection, bundle)
    assert not inspection.files_compatible
    assert inspection.runtime_files_compatible == (not automatic)
    assert bool(shared and shared.reusable and shared.calc_files_ready) == (not automatic)
    assert prepare_shared_proxy_update(root, game, bundle, prefer_packaged_upgrade=True).changes_files == explicit
    assert receipt.read_bytes() == b"external"
    assert (game / name).read_bytes() == b"peer"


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
