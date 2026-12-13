# 用共用件记录与专用件签名验证 Calc 的两种部署，不启动游戏进程。
from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
import sys

import pytest

from src.integrations.components import native_files
from src.integrations.components._calc_private_manifest import (
    CALC_PRIVATE_MANIFEST_NAME, CALC_PRIVATE_MANIFEST_ROLE,
    CALC_PRIVATE_PLUGIN_PATHS, authenticate_calc_private_manifest,
)
from src.integrations.components.loader_workspace import (
    inspect_native_loader_workspace, prepare_native_loader_workspace,
)
from src.integrations.components.native_plugin_bundle import inspect_native_plugin_bundle, native_deployment_paths
from src.integrations.components.shared_catalog_discovery import SHARED_CATALOG_NAME
from tests.plugins.test_shared_market_offer import _calc_envelope, claim, shared_rows
from tests.plugins.test_shared_market_offer import private_signer as private_signer
from tools.release.native_component_bundle_build import native_distribution_path


pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Calc publisher uses Windows CNG')


def _facts(data):
    return {'size': len(data), 'sha256': sha256(data).hexdigest()}


def _private_proof(sign, files, *, hud_version="6.1.2"):
    return json.dumps({'components': [sign(claim(
        k, _facts(v), hud_version if k == CALC_PRIVATE_PLUGIN_PATHS[0] else '6.1.2',
    )) for k, v in files.items()]}).encode()


@pytest.fixture
def private_delivery(private_signer):
    application, sign = private_signer
    path = application / 'component-bundle.json'
    payload = json.loads(path.read_bytes())
    roles = payload['roles']
    payload['upgrade_from_sets'] = [{relative: payload['files'][roles[role]]
                                    for role, relative in native_deployment_paths(payload['layout'], roles).items()}]

    def declare(relative, data):
        (application / relative).write_bytes(data)
        payload['files'][relative] = _facts(data)['sha256']
        payload['file_sizes'][relative] = len(data)

    for role in ('hud_signature', 'performance_signature', 'capture_signature', 'user_signature', 'training_signature'):
        relative = roles.pop(role)
        del payload['files'][relative], payload['file_sizes'][relative]
        (application / relative).unlink()
    host = application / roles['host']
    prior_host = host.read_bytes()
    declare(roles['host'], prior_host + b'NTE_CALC_PRIVATE_PLUGIN_MANIFEST_HOST_V1\0nte.component/1\n')
    metadata_path = (application / roles['capture_source']).with_name('capture-component.json')
    metadata = json.loads(metadata_path.read_bytes())
    metadata['protection']['binaries']['d3d12.dll']['sha256'] = payload['files'][roles['host']]
    declare(metadata_path.relative_to(application).as_posix(), json.dumps(metadata).encode())
    private = {f'plugins/{Path(roles[role]).name}': (application / roles[role]).read_bytes()
               for role in ('hud_plugin', 'performance_plugin')}
    proof_path = host.with_name(CALC_PRIVATE_MANIFEST_NAME)
    roles[CALC_PRIVATE_MANIFEST_ROLE] = proof_path.relative_to(application).as_posix()
    declare(roles[CALC_PRIVATE_MANIFEST_ROLE], _private_proof(sign, private))
    from src.integrations.components._component_records import MIN_SHARED_VERSIONS

    roles['shared_manifest'] = host.with_name(SHARED_CATALOG_NAME).relative_to(application).as_posix()
    common = dict(version='6.1.2', capture_capabilities=sorted(payload['capabilities']),
                  members={k: _facts((host.parent / k).read_bytes()) for k in MIN_SHARED_VERSIONS})
    declare(roles['shared_manifest'], _calc_envelope(shared_rows(common)))
    path.write_text(json.dumps(payload), encoding='utf-8')
    bundle = inspect_native_plugin_bundle(application)
    assert bundle.ready, bundle.issues
    return application, bundle, common, prior_host, private, sign


def _deploy(mode, application, directory):
    options = dict(application_root=application, operation_guard=lambda _: None, game_running=lambda: False)
    if mode == 'loader':
        return prepare_native_loader_workspace(workspace_path=directory, **options)
    game = directory / 'HTGame.exe'
    game.touch()
    return native_files.deploy_native_plugin(game_executable_path=game, **options)


@pytest.mark.parametrize('mode', ['d3d12', 'loader'])
@pytest.mark.parametrize('case', ['first_and_reuse', 'repair_private', 'tampered_private', 'old_host', 'old_host_upgrade'])
def test_private_proof_with_both_deployment_paths(tmp_path, private_delivery, mode, case):
    application, bundle, common, prior_host, private, sign = private_delivery
    directory = tmp_path / mode
    directory.mkdir()
    if mode == 'd3d12':
        (directory / 'HTGame.exe').write_bytes(b'never executed')
    proof = directory / CALC_PRIVATE_MANIFEST_NAME
    if case != 'first_and_reuse':
        (directory / 'plugins').mkdir()
        for relative in common['members']:
            role = next(role for role, destination in bundle.deployment_paths.items() if destination == relative)
            data = (application / bundle.roles[role]).read_bytes()
            (directory / relative).write_bytes(data)
        installed = dict(common, members=dict(common['members']))
        if case in {'old_host', 'old_host_upgrade'}:
            (directory / 'd3d12.dll').write_bytes(prior_host)
            installed['versions'] = {'d3d12.dll': '6.1.0' if case == 'old_host_upgrade' else common['version']}
            installed['members']['d3d12.dll'] = _facts(prior_host)
        (directory / SHARED_CATALOG_NAME).write_bytes(_calc_envelope(shared_rows(installed)))
        if case in {'repair_private', 'tampered_private'}:
            older = dict(private)
            older[CALC_PRIVATE_PLUGIN_PATHS[0]] = b'authorized previous HUD'
            proof.write_bytes(_private_proof(sign, older, hud_version='6.0.0'))
            for relative, data in older.items():
                (directory / relative).write_bytes(data if case == 'repair_private' else data + b'bad')

    monitored = (*common['members'], SHARED_CATALOG_NAME)
    before = {path: (directory / path).read_bytes() for path in monitored if (directory / path).is_file()}
    if case in {'tampered_private', 'old_host'}:
        with pytest.raises(native_files.NativeComponentExistingSetUnverified):
            _deploy(mode, application, directory)
        assert all((directory / name).read_bytes() == value for name, value in before.items())
        return

    _deploy(mode, application, directory)
    assert proof.read_bytes() == (application / bundle.roles[CALC_PRIVATE_MANIFEST_ROLE]).read_bytes()
    assert all((directory / path).read_bytes() == data for path, data in private.items())
    assert not any(directory.rglob('*.sig'))
    changed = {name for name, data in before.items() if (directory / name).read_bytes() != data}
    assert changed == ({'d3d12.dll', SHARED_CATALOG_NAME} if case == 'old_host_upgrade' else set())
    if mode == 'loader':
        assert inspect_native_loader_workspace(application_root=application, workspace_path=directory).files_compatible
    stamped = {name: (directory / name).stat().st_mtime_ns for name in (*monitored, *private, proof.name)}
    _deploy(mode, application, directory)
    assert stamped == {name: (directory / name).stat().st_mtime_ns for name in stamped}


@pytest.mark.parametrize(("manual", "missing", "installed_version", "extra_capability"), [
    (False, True, "6.1.1", False),
    (True, False, "6.1.1", False),
    (True, True, "6.1.1", False),
    (True, True, "6.1.3", False),
    (True, True, "6.1.1", True),
])
def test_manual_deployment_preserves_compatible_shared_components(
    tmp_path, private_delivery, manual, missing, installed_version, extra_capability,
):
    from src.integrations.components.inspection import inspect_deployed_native_plugin
    from src.integrations.components.shared_catalog_discovery import prepare_shared_proxy_update

    application, bundle, common, _, private, sign = private_delivery
    directory = tmp_path / "game"
    directory.mkdir()
    (directory / "plugins").mkdir()
    executable = directory / "HTGame.exe"
    executable.touch()
    combat = "plugins/NTE_PluginCombat.dll"
    hud = CALC_PRIVATE_PLUGIN_PATHS[0]
    for role, relative in bundle.deployment_paths.items():
        if relative in common["members"] or relative == CALC_PRIVATE_MANIFEST_NAME or relative in private:
            (directory / relative).write_bytes((application / bundle.roles[role]).read_bytes())
    (directory / combat).write_bytes(b"inert signed previous Combat")
    claims = dict(common, version=installed_version, members=dict(common["members"]))
    claims["members"][combat] = _facts((directory / combat).read_bytes())
    if extra_capability:
        claims["capture_capabilities"] = sorted([*common["capture_capabilities"], "fixture.extra"])
    catalog = directory / SHARED_CATALOG_NAME
    catalog.write_bytes(_calc_envelope(shared_rows(claims)))
    if missing:
        (directory / hud).unlink()

    def inspect():
        return inspect_deployed_native_plugin(application_root=application, game_executable_path=executable)

    def facts():
        return {str(path.relative_to(directory).as_posix()): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in directory.rglob("*") if path.is_file() and path.name != ".nte-proxy.lock"}

    before = facts()
    state = inspect()
    assert not state.files[combat].matches_bundle
    assert state.runtime_files_compatible is not missing
    assert len(state.issues) == int(missing)
    assert all(combat not in detail for detail in state.issues)
    auto = prepare_shared_proxy_update(application, directory, bundle)
    assert set(auto.previous_files) == ({hud} if missing else set())
    expected = {hud} if missing else set()
    result = native_files.deploy_native_plugin(application_root=application, game_executable_path=executable,
        operation_guard=lambda _: None, game_running=lambda: False, prefer_packaged_upgrade=manual)
    assert set(result.managed_files) == expected - {SHARED_CATALOG_NAME}
    after = facts()
    assert {name for name in after if before.get(name) != after[name]} == expected
    assert inspect().runtime_files_compatible
    assert not native_files.has_pending_native_update(directory)


@pytest.mark.parametrize(("installed_version", "upgrade"), [
    ("6.0.0-calc-test.20261212.11", True),
    ("6.1.0", False),
    ("6.1.1", False),
    ("6.1.10", False),
    ("6.2.0", False),
])
def test_calc_shared_minimum_is_inclusive_without_requiring_latest(
    tmp_path, private_delivery, installed_version, upgrade,
):
    from types import SimpleNamespace
    from src.integrations.components.inspection import inspect_deployed_native_plugin
    from src.integrations.components.shared_catalog_discovery import (
        automatic_proxy_write_allowed, inspect_calc_shared_directory, prepare_shared_proxy_update,
    )
    from src.services.components.upgrade_guide import inspect_upgrade_evidence

    application, bundle, common, _, private, sign = private_delivery
    game, loader = tmp_path / "game", tmp_path / "loader"
    package_claims = common
    combat = "plugins/NTE_PluginCombat.dll"
    old_combat = b"inert other signed Combat"
    claims = dict(package_claims, versions={combat: installed_version}, members=dict(package_claims["members"]))
    claims["members"][combat] = _facts(old_combat)
    for directory in (game, loader):
        (directory / "plugins").mkdir(parents=True)
        for role, relative in bundle.deployment_paths.items():
            if relative in common["members"] or relative == CALC_PRIVATE_MANIFEST_NAME or relative in private:
                (directory / relative).write_bytes((application / bundle.roles[role]).read_bytes())
        (directory / combat).write_bytes(old_combat)
        (directory / SHARED_CATALOG_NAME).write_bytes(_calc_envelope(shared_rows(claims)))

    assert inspect_native_loader_workspace(application_root=application, workspace_path=loader).files_compatible is not upgrade
    if upgrade:
        with pytest.raises(ValueError):
            inspect_calc_shared_directory(game, bundle)
    else:
        assert inspect_calc_shared_directory(game, bundle).records[combat].version == installed_version
    expected = {combat, SHARED_CATALOG_NAME} if upgrade else set()
    plan = prepare_shared_proxy_update(application, game, bundle)
    assert set(plan.previous_files) == expected
    assert plan.waits_for_version_confirmation is upgrade
    exe = game / "HTGame.exe"
    exe.touch()
    observed = inspect_deployed_native_plugin(application_root=application, game_executable_path=exe)
    assert automatic_proxy_write_allowed(application, game, bundle, observed) is None
    guidance = dict(application_root=application, game_path=str(exe))
    evidence = inspect_upgrade_evidence(**guidance, deployment={})
    assert evidence.kind == ("signed_version_update" if upgrade else "ready")
    loader_evidence = inspect_upgrade_evidence(**guidance, deployment={
        "loading_method": "loader", "native_workspace_root": str(loader), "deployment_layout": bundle.layout,
    }, loader=SimpleNamespace(inspect_native_workspace=lambda: inspect_native_loader_workspace(
        application_root=application, workspace_path=loader,
    )))
    assert loader_evidence.kind == evidence.kind

    def facts(directory):
        return {p.relative_to(directory).as_posix(): p.read_bytes()
                for p in directory.rglob("*") if p.is_file() and p.name not in {"HTGame.exe", ".nte-proxy.lock"}}
    for mode, directory in (("d3d12", game), ("loader", loader)):
        before = facts(directory)
        _deploy(mode, application, directory)
        after = facts(directory)
        assert {key for key in after if before.get(key) != after[key]} == expected
        assert inspect_calc_shared_directory(directory, bundle).records[combat].version == (package_claims["version"] if upgrade else installed_version)


def test_signed_private_contract_does_not_authorize_shared_roles(private_delivery):
    application, bundle, _, _, private, sign = private_delivery
    raw = (application / bundle.roles[CALC_PRIVATE_MANIFEST_ROLE]).read_bytes()
    assert set(authenticate_calc_private_manifest(raw)) == set(CALC_PRIVATE_PLUGIN_PATHS)
    with pytest.raises(ValueError):
        authenticate_calc_private_manifest(_private_proof(sign, {**private, 'd3d12.dll': b'not a private role'}))
    tampered = json.loads(raw)
    tampered['components'][0]['payload'] += ' '
    with pytest.raises(ValueError):
        authenticate_calc_private_manifest(json.dumps(tampered).encode())
    source = 'third_party/native-capture/capture/' + CALC_PRIVATE_MANIFEST_NAME
    assert native_distribution_path(source) == 'native-capture/' + CALC_PRIVATE_MANIFEST_NAME


@pytest.mark.parametrize('mode', ['d3d12', 'loader'])
@pytest.mark.parametrize('tampered', [False, True])
def test_only_reviewed_detached_legacy_set_migrates(tmp_path, private_delivery, mode, tampered):
    application, bundle, _, _, _, _ = private_delivery
    directory = tmp_path / mode
    copytree(tmp_path / 'stage', directory)
    old_sig = directory / (CALC_PRIVATE_PLUGIN_PATHS[0] + '.sig')
    if tampered:
        old_sig.write_bytes(b'not the reviewed predecessor')
        with pytest.raises(native_files.NativeComponentExistingSetUnverified):
            _deploy(mode, application, directory)
        assert not (directory / CALC_PRIVATE_MANIFEST_NAME).exists()
        assert not (directory / SHARED_CATALOG_NAME).exists()
        return
    old = old_sig.read_bytes()
    if mode == 'loader':
        assert not inspect_native_loader_workspace(application_root=application, workspace_path=directory).files_compatible
    else:
        from src.integrations.components.inspection import inspect_deployed_native_plugin
        (directory / 'HTGame.exe').touch()
        assert not inspect_deployed_native_plugin(
            application_root=application, game_executable_path=directory / 'HTGame.exe',
        ).runtime_files_compatible
    _deploy(mode, application, directory)
    assert old_sig.read_bytes() == old  # 旧目录的旁签不参与新版验签，也不在这步删除。
    assert (directory / CALC_PRIVATE_MANIFEST_NAME).read_bytes() == (
        application / bundle.roles[CALC_PRIVATE_MANIFEST_ROLE]).read_bytes()


@pytest.mark.parametrize("mode", ["d3d12", "loader"])
def test_cleanup_catalog_only_and_partial_repair(tmp_path, private_delivery, mode):
    application, bundle, common, _, private, _ = private_delivery
    directory = tmp_path / mode
    directory.mkdir()
    source = (application / bundle.roles["host"]).parent
    catalog = directory / SHARED_CATALOG_NAME
    catalog.write_bytes((source / catalog.name).read_bytes())
    _deploy(mode, application, directory)
    assert all((directory / p).is_file() for p in (*common["members"], *private, CALC_PRIVATE_MANIFEST_NAME))
    target = directory / "plugins/NTE_PluginCombat.dll"
    previous = target.read_bytes()
    target.unlink()
    _deploy(mode, application, directory)
    assert target.read_bytes() == previous
    target.write_bytes(b"unknown")
    with pytest.raises(native_files.NativeComponentExistingSetUnverified):
        _deploy(mode, application, directory)
    assert target.read_bytes() == b"unknown"


@pytest.mark.parametrize("mode", ["d3d12", "loader"])
def test_individual_mixed_releases(tmp_path, private_delivery, mode):
    from src.integrations.components._component_records import MIN_PRIVATE_VERSIONS, MIN_SHARED_VERSIONS
    from src.integrations.components._shared_approval_binding import authenticate_calc_shared_manifest
    from src.integrations.components.inspection import inspect_deployed_native_plugin
    from tools.release.component_records import assemble_manifest, component_claim

    app, bundle, common, _, private, sign = private_delivery
    source = (app / bundle.roles["host"]).parent
    game = tmp_path / mode
    game.mkdir()
    (game / "HTGame.exe").touch()
    (game / "plugins").mkdir()
    combat, user = "plugins/NTE_PluginCombat.dll", "plugins/NTE_PluginUser.dll"
    hud, perf = CALC_PRIVATE_PLUGIN_PATHS

    def records(directory, versions, shared):
        claims = [component_claim(directory, name, versions.get(name, "6.1.2"), "b" * 40,
                                  common["capture_capabilities"] if name == combat else [])
                  for name in (MIN_SHARED_VERSIONS if shared else MIN_PRIVATE_VERSIONS)]
        if shared:
            return [{"payload": json.dumps(claim)} for claim in claims]
        return [sign(claim) for claim in claims]

    def report():
        if mode == "loader":
            return inspect_native_loader_workspace(application_root=app, workspace_path=game).issues
        return inspect_deployed_native_plugin(application_root=app, game_executable_path=game / "HTGame.exe").issues

    for name in (*common["members"], *private):
        (game / name).write_bytes((source / name).read_bytes())
    with pytest.raises(ValueError):
        assemble_manifest(source, [{"payload": row["payload"]} for row in records(source, {}, False)], shared=False)
    with pytest.raises(ValueError):
        assemble_manifest(source, [sign(json.loads(row["payload"])) for row in records(source, {}, True)], shared=True)
    for name in (combat, user, hud, perf):
        (game / name).write_bytes(("other " + name).encode())
    versions = {combat: "6.0.0-calc-test.20261212.8", user: "6.3.0", hud: "6.2.0", perf: "5.9.0"}
    catalog = game / SHARED_CATALOG_NAME
    installed = records(game, versions, True)
    catalog.write_bytes(_calc_envelope({"components": installed}))
    (game / CALC_PRIVATE_MANIFEST_NAME).write_bytes(json.dumps({"components": records(game, versions, False)}).encode())
    before = (game / user).read_bytes(), (game / user).stat().st_mtime_ns
    issues = report()
    assert len(issues) == 2 and all(any(p in item for item in issues) for p in (combat, perf)), issues
    if mode == "loader":
        _deploy(mode, app, game)
    else:
        native_files.deploy_native_plugin(application_root=app, game_executable_path=game / "HTGame.exe",
            prefer_packaged_upgrade=True, operation_guard=lambda _: None, game_running=lambda: False)
    assert before == ((game / user).read_bytes(), (game / user).stat().st_mtime_ns)
    assert not report()
    for name in (combat, hud, perf):
        assert (game / name).read_bytes() == (source / name).read_bytes()
    current = authenticate_calc_shared_manifest(catalog.read_bytes())
    assert current.records[user].version == "6.3.0" and current.records[combat].version == "6.1.2"
    (game / combat).unlink()
    _deploy(mode, app, game)
    assert not report()
    assert before == ((game / user).read_bytes(), (game / user).stat().st_mtime_ns)
    # 仅专用件过旧也要有升级入口，不能因共用件合格就跳过。
    (game / hud).write_bytes(b"older HUD")
    private_proof = records(game, {hud: "5.9.0"}, False)
    (game / CALC_PRIVATE_MANIFEST_NAME).write_bytes(json.dumps({"components": private_proof}).encode())
    issues = report()
    assert len(issues) == 1 and hud in issues[0], issues
    if mode == "d3d12":
        from src.services.components.upgrade_guide import inspect_upgrade_evidence
        evidence = inspect_upgrade_evidence(application_root=app, game_path=str(game / "HTGame.exe"), deployment={})
        assert evidence.kind == "signed_version_update"
    (game / user).write_bytes(b"unexpected bytes")
    with pytest.raises(native_files.NativeComponentExistingSetUnverified):
        _deploy(mode, app, game)
    assert (game / user).read_bytes() == b"unexpected bytes"


@pytest.mark.parametrize('mode', ['d3d12', 'loader'])
@pytest.mark.parametrize('case', ['old_shared', 'retired_row', 'old_private', 'wrong_private_signature'])
def test_old_proofs_never_authorize_runtime_or_automatic_replacement(tmp_path, private_delivery, mode, case):
    from src.integrations.components.inspection import inspect_deployed_native_plugin

    app, _, common, _, _, sign = private_delivery
    folder = tmp_path / mode
    folder.mkdir()
    _deploy(mode, app, folder)
    catalog = folder / SHARED_CATALOG_NAME
    private = folder / CALC_PRIVATE_MANIFEST_NAME
    if case == 'old_shared':
        catalog.write_bytes(_calc_envelope(sign(common)))
    elif case == 'retired_row':
        rows = shared_rows(common)
        row = rows['components'][0]
        rows['components'][0] = sign(json.loads(row['payload']))
        catalog.write_bytes(_calc_envelope(rows))
    elif case == 'old_private':
        private.write_bytes(json.dumps(sign({'schema': 'nte.calc-private-plugin-manifest/1'})).encode())
    else:
        rows = json.loads(private.read_bytes())
        rows['components'][0]['payload'] += ' '
        private.write_bytes(json.dumps(rows).encode())
    if mode == 'loader':
        assert not inspect_native_loader_workspace(application_root=app, workspace_path=folder).files_compatible
    else:
        state = inspect_deployed_native_plugin(application_root=app, game_executable_path=folder / 'HTGame.exe')
        assert not state.runtime_files_compatible

    def snapshot():
        return {path: path.read_bytes() for path in folder.rglob('*') if path.is_file()}

    before = snapshot()
    with pytest.raises(native_files.NativeComponentExistingSetUnverified):
        _deploy(mode, app, folder)
    assert snapshot() == before
