# 验证组件历史只按原路径及完整签名布局继承，发行检查不改文件。
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from src.integrations.components import native_plugin_bundle as nb
from tools.release import component_history as history


def package():
    roles = {role: "bundle/" + name for role, name in nb.TOOLKIT_PATHS.items()}
    files = {name: str(index) * 64 for index, name in enumerate(roles.values(), 1)}
    roles[nb.TOOLKIT_ROLE] = "profile.json"
    return dict(layout=nb.SPLIT_PLUGIN_LAYOUT, roles=roles, files=files)


def signed_set():
    return {name: f"{index:064x}" for index, name in enumerate(
        nb.native_deployment_paths(nb.SPLIT_PLUGIN_LAYOUT).values(), 10
    )}


def test_preserves_original_paths_and_cohorts_without_mutation():
    previous = package()
    previous["upgrade_from"] = {"NTE_Capture.dll": ["A" * 64], "d3d12.dll": ["b" * 64]}
    previous["upgrade_from_sets"] = [signed_set()]
    new = package()
    for source in new["files"]:
        new["files"][source] = "f" * 64
    new["upgrade_from"] = {"NTE_Capture.dll": ["a" * 64], "d3d12.dll": ["c" * 64]}
    original = deepcopy(new)
    merged = history.inherit_history(previous, new)
    assert new == original
    assert history.inherit_history(previous, merged) == merged
    assert merged["upgrade_from_sets"] == [signed_set()]
    single = merged["upgrade_from"]
    assert set(single) == {*nb.TOOLKIT_PATHS.values(), "NTE_Capture.dll"}
    assert single["NTE_Capture.dll"] == ["a" * 64]
    for role, name in nb.TOOLKIT_PATHS.items():
        expected = {previous["files"][previous["roles"][role]]}
        if role == "host":
            expected.update({"b" * 64, "c" * 64})
        assert set(single[name]) == expected


def test_rejects_partial_signature_and_unreviewed_layout():
    old = package()
    partial = signed_set()
    partial.pop("plugins/NTE_PluginHUD.dll.sig")
    old["upgrade_from_sets"] = [partial]
    with pytest.raises(ValueError):
        history.inherit_history(old, package())
    old["roles"].pop(nb.TOOLKIT_ROLE)
    with pytest.raises(ValueError):
        history.inherit_history(old, package())


def test_gate_and_atomic_repair(tmp_path, monkeypatch):
    old = package()
    old["upgrade_from_sets"] = [signed_set()]
    path = tmp_path / history.MANIFEST
    path.parent.mkdir(parents=True)
    initial = json.dumps(package()).encode()
    path.write_bytes(initial)
    monkeypatch.setattr(history, "_previous", lambda root, current: old)
    monkeypatch.setattr(history, "native_component_build_inputs", lambda root: None)
    with pytest.raises(ValueError, match="历史缺失"):
        history.check_history(tmp_path)
    assert path.read_bytes() == initial
    assert history.check_history(tmp_path, write=True)
    assert json.loads(path.read_bytes()) == old
    assert not history.check_history(tmp_path, write=True)
    path.write_bytes(initial)

    def reject_changed(root):
        if path.read_bytes() != initial:
            raise ValueError("invalid")

    monkeypatch.setattr(history, "native_component_build_inputs", reject_changed)
    with pytest.raises(ValueError, match="invalid"):
        history.check_history(tmp_path, write=True)
    assert path.read_bytes() == initial


def test_old_pe_history_is_exact_and_never_a_current_candidate(tmp_path, monkeypatch):
    manifest = tmp_path / history.MANIFEST
    manifest.parent.mkdir(parents=True)
    member = tmp_path / "example.bin"
    member.write_bytes(b"abc")
    payload = dict(plugin_policy="toolkit-pe-v1", files={member.name: hashlib.sha256(b"abc").hexdigest()},
                   file_sizes={member.name: 3})
    raw = json.dumps(payload).encode()
    manifest.write_bytes(raw)
    monkeypatch.setattr(history, "_PREVIOUS_PE_SHA256", hashlib.sha256(raw).hexdigest())
    assert history._validated_previous(tmp_path) == payload
    with pytest.raises(ValueError):
        history._validated(tmp_path)
    member.write_bytes(b"xyz")
    with pytest.raises(ValueError, match="摘要"):
        history._validated_previous(tmp_path)
    member.write_bytes(b"abcd")
    with pytest.raises(ValueError, match="大小"):
        history._validated_previous(tmp_path)
    member.unlink()
    with pytest.raises(ValueError, match="集合"):
        history._validated_previous(tmp_path)
    member.write_bytes(b"abc")
    manifest.write_bytes(raw + b" ")
    with pytest.raises(ValueError):
        history._validated_previous(tmp_path)


def test_shipped_history():
    root = Path(__file__).resolve().parents[2]
    bundle = nb.inspect_native_plugin_bundle(root)
    assert bundle.ready
    assert {
        "5fa57cbaa1b1be281d51ab5d6281ed5a83a496f64fccebb4986632a42c2951b8",
        "e3711292bbeba7ce08d43cc5998383098c95b2e64b744cb97da6b8a29947330f",
    } <= set(bundle.upgrade_from["NTE_Capture.dll"])
    assert not history.check_history(root)
