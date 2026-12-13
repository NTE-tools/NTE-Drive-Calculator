# 覆盖旧组件升级证据与首次安装不误报的公共行为。
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from src.integrations.components.shared_catalog_discovery import SHARED_CATALOG_NAME
from src.services.components.upgrade_guide import inspect_upgrade_evidence
from tests.plugins.test_shared_market_offer import _calc_envelope, _sha, private_signer as private_signer, shared_rows
from tests.plugins.test_calc_private_manifest import private_delivery as private_delivery, _deploy


def _game(tmp_path):
    executable = tmp_path / "HTGame.exe"
    executable.write_bytes(b"fixture")
    return executable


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
