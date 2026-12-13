# 四件交付只用合成文件；验证两种部署路径与旧件隔离，不运行任何 DLL。
import json
from pathlib import Path

import pytest

from src.integrations.components import native_plugin_bundle as nb
from src.integrations.components.inspection import inspect_deployed_native_plugin
from src.integrations.components.loader_workspace import inspect_native_loader_workspace
from src.integrations.components.native_files import NativeComponentExistingSetUnverified
from src.integrations.components.shared_catalog_discovery import SHARED_CATALOG_NAME
from tests.plugins.test_calc_private_manifest import _deploy
from tests.plugins.test_native_performance_control import config_payload, performance_session
from tests.plugins.test_native_plugin_bundle import make_bundle, write_manifest
from tests.plugins.test_shared_market_offer import _calc_envelope, _sha, shared_rows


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

    members, binaries = {}, {}
    for role, name in nb.TOOLKIT_PATHS.items():
        facts = members[name] = add(role, "native/" + name, ("fixture:" + role).encode())
        binaries[Path(name).name] = dict(
            sha256=facts["sha256"], functions=1, packed=role != "host",
            receipt_sha256="e" * 64, original_sha256="f" * 64,
            profile={"name": "selected-functions-v1", "options": ["StripDebugInfo"] + ([] if role == "host" else ["Pack"])})
    proof = shared_rows(dict(members=members, version="6.1.2", capture_capabilities=p["capabilities"]))
    add("shared_manifest", "native/" + SHARED_CATALOG_NAME, _calc_envelope(proof))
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
    names = {*nb.TOOLKIT_PATHS.values(), SHARED_CATALOG_NAME}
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


@pytest.mark.parametrize("failure", ["mixed", "no_catalog", "missing", "trace", "proof", "tampered"])
def test_toolkit_rejects_invalid_delivery(toolkit, failure):
    root, p = toolkit
    roles = p["roles"]
    if failure == "mixed":
        roles["hud_plugin"] = roles["capture_plugin"]
    elif failure == "no_catalog":
        del roles["shared_manifest"]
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
    names = {*nb.TOOLKIT_PATHS.values(), SHARED_CATALOG_NAME, receipt.name}
    before = {name: (game / name).read_bytes() for name in names}
    result = cleanup_native_plugin(
        game_executable_path=game / "HTGame.exe",
        managed_files={host: "b" * 64}, game_running=lambda: False,
    )
    assert result.status == "conflict"
    assert before == {name: (game / name).read_bytes() for name in names}
