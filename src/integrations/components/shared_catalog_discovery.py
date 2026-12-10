# 免安装共用组件只读识别：在同一目录核对市场原件及实际文件。
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import sys

from src.app.version import __version__

from src.integrations.components._shared_approval_binding import (
    ApprovalExpectation, AuthenticatedSharedApproval, _client_execution_identity, _plain,
    authenticate_shared_approval, match_component_clients, match_signed_approval, read_bounded_proof_file,
)
from src.integrations.components._shared_market_offer import (
    MAX_MARKET_CATALOG, SHARED_PROXY_PATHS as _SHARED_PROXY_PATHS,
    VerifiedSharedMarketOffer, parse_verified_shared_market_offer,
)
from src.integrations.components.inspection import (
    NativePluginDeploymentInspection, _SignedDiskStamp, _read_signed_target, _signed_disk_stamp,
    automatic_deployment_files_ok, deployed_signed_snapshot_current,
)
from src.integrations.components.native_plugin_bundle import (
    HUD_DEPLOYMENT_PATHS, PERFORMANCE_DEPLOYMENT_PATHS, SPLIT_PLUGIN_LAYOUT, NativePluginBundleInspection,
)
from src.integrations.components.native_update_intent import has_pending_native_update


SHARED_CATALOG_NAME = '.nte-shared-market.json'
# Calc 专用件由随包清单核对，不是市场成员，也不由市场凭据授权替换。
_CALC_PRIVATE_PATHS = (*HUD_DEPLOYMENT_PATHS.values(), *PERFORMANCE_DEPLOYMENT_PATHS.values())


@dataclass(frozen=True)
class VerifiedSharedDirectory:
    catalog_name: str
    market_offer: VerifiedSharedMarketOffer
    approval_payload_sha256: str


def inspect_shared_catalogs_in_directory(
    directory: Path, baseline: NativePluginBundleInspection, *,
    calc_client: tuple[str, Path, Path], toolkit_client: tuple[str, Path] | None = None,
    expected_calc_core_sha256: str | None = None,
) -> VerifiedSharedDirectory:
    """只核对实际文件与已签范围，不加载组件、不授权替换或清理。"""
    _plain(directory, directory=True)
    if not baseline.ready or baseline.layout != SPLIT_PLUGIN_LAYOUT or baseline.capture_protocol_version is None:
        raise ValueError('signed Calc baseline is not available')
    if has_pending_native_update(directory):
        raise ValueError('shared directory has an unfinished component update')

    try:
        offer = parse_verified_shared_market_offer(
            read_bounded_proof_file(directory / SHARED_CATALOG_NAME, limit=MAX_MARKET_CATALOG),
        )
        if (approval := offer.component_approval) is not None:
            if (approval.protocol_version != baseline.capture_protocol_version
                    or not baseline.native_capabilities <= approval.capabilities):
                raise ValueError('approved manifest does not cover the Calc capabilities')
            approval_digest = match_component_clients(
                approval, calc_client, toolkit_client, expected_calc_core_sha256=expected_calc_core_sha256,
            )
        else:
            assert offer.archive_sha256 is not None
            approval_digest = match_signed_approval(
                (offer.approval_payload, offer.approval_signature),
                ApprovalExpectation(offer.source_commit, offer.archive_sha256, offer.members,
                                    baseline.capture_protocol_version, baseline.native_capabilities),
                calc_client, toolkit_client, allow_more_capabilities=True,
                expected_calc_core_sha256=expected_calc_core_sha256,
            )
    except (OSError, ValueError) as error:
        raise ValueError('no local signed market and Calc approval pair covers these exact installed files') from error

    members = (*_SHARED_PROXY_PATHS, SHARED_CATALOG_NAME)
    before = _signed_disk_stamp(directory, members)
    if before is None or before.name_conflicts:
        raise ValueError('shared directory component layout is not stable and canonical')
    matches = _matches_signed_targets(directory, dict(offer.members))
    if before != _signed_disk_stamp(directory, members) or has_pending_native_update(directory):
        raise ValueError('shared directory changed while verifying components')
    if not matches:
        raise ValueError('no local signed market and Calc approval pair covers these exact installed files')
    return VerifiedSharedDirectory(SHARED_CATALOG_NAME, offer, approval_digest)


def _matches_signed_targets(directory: Path, members: dict[str, tuple[int, str]]) -> bool:
    try:
        return all(
            _read_signed_target(directory / path, size, has_previous_identity=False) == (digest, size)
            for path, (size, digest) in members.items()
        )
    except OSError:
        return False


_RUNTIME_WATCH_PATHS = (*_SHARED_PROXY_PATHS, SHARED_CATALOG_NAME)


@dataclass(frozen=True)
class SharedRuntimeObservation:
    game_directory: Path
    executables: tuple[Path, Path]
    stamp: tuple[_SignedDiskStamp, tuple[int, ...], tuple[int, ...]] | None
    reusable: bool
    calc_files_ready: bool


@dataclass(frozen=True)
class SharedProxyUpdate:
    source: Path | None
    previous_files: dict[str, str | None] | None  # None 时沿用已有整包部署门禁。
    selected_manifest_sha256: str | None
    preserved_files: dict[str, str]
    catalog_only: bool = False

    @property
    def changes_files(self) -> bool:
        return self.previous_files is None or bool(self.previous_files)


def _packaged_shared_catalog(root: Path, bundle: NativePluginBundleInspection) -> Path:
    return (root / bundle.roles['host']).parent / SHARED_CATALOG_NAME


def shared_proxy_package_changes(root: Path, bundle: NativePluginBundleInspection, directory: Path) -> bool:
    try:
        update = prepare_shared_proxy_update(root, directory, bundle)
        return update is not None and update.changes_files
    except (OSError, ValueError):
        # 有清单但核对失败，交由已有部署门禁报告，不能误报已就绪。
        return True


def _authenticate(offer: VerifiedSharedMarketOffer) -> AuthenticatedSharedApproval:
    if offer.component_approval is not None:
        return offer.component_approval
    assert offer.archive_sha256 is not None
    return authenticate_shared_approval(
        (offer.approval_payload, offer.approval_signature), source_commit=offer.source_commit,
        archive_sha256=offer.archive_sha256, members=offer.members,
    )


def prepare_shared_proxy_update(
    root: Path, directory: Path, bundle: NativePluginBundleInspection,
) -> SharedProxyUpdate | None:
    # 共用套适配时不替换；升级只按验签后的 UETools 版本及双方能力决定。
    if not bundle.ready or bundle.layout != SPLIT_PLUGIN_LAYOUT:
        return None
    source = _packaged_shared_catalog(root, bundle)
    catalog = directory / SHARED_CATALOG_NAME
    footprint = (*_SHARED_PROXY_PATHS, *_CALC_PRIVATE_PATHS, SHARED_CATALOG_NAME)
    before = _signed_disk_stamp(directory, footprint)
    try:
        old_raw = read_bounded_proof_file(catalog, limit=MAX_MARKET_CATALOG)
    except FileNotFoundError:
        old_raw = None
        raw = _packaged_catalog_bytes(source)
        if raw is None:
            return None
    if before is None or before.name_conflicts or has_pending_native_update(directory):
        raise ValueError('shared component paths are not stable and canonical')

    desktop, core = _runtime_desktop_executable(), bundle.roles.get('core')
    if desktop is None or core is None:
        raise ValueError('no verified Calc release identity')
    calc = _client_execution_identity((__version__, desktop, root / core))
    if calc[-1] != bundle.files[core]:
        raise ValueError('executed capture Core does not match the verified Calc bundle')

    def supports_calc(approval: AuthenticatedSharedApproval) -> bool:
        return (approval.protocol_version == bundle.capture_protocol_version
                and bundle.native_capabilities <= approval.capabilities and calc in approval.calc_builds)

    deploy_roles = {path: role for role, path in bundle.deployment_paths.items()}

    def bundled_member(path: str) -> tuple[int, str]:
        role = deploy_roles.get(path)
        if role is None:
            raise ValueError('packaged files do not cover the signed shared projection')
        relative = bundle.roles[role]
        return _plain(root / relative).st_size, bundle.files[relative]

    if old_raw is None:
        selected = parse_verified_shared_market_offer(raw)
        if not supports_calc(_authenticate(selected)) or any(
            bundled_member(path) != selected.members[path] for path in selected.members
        ):
            raise ValueError('packaged files do not match the approved Calc projection')
        return SharedProxyUpdate(source, None, sha256(raw).hexdigest(), {}, selected.component_approval is not None)

    old = parse_verified_shared_market_offer(old_raw)
    previous = _authenticate(old)
    shared = dict(old.members)
    if not _matches_signed_targets(directory, shared):
        raise ValueError('installed files do not match the signed shared projection')

    private: dict[str, str | None] = {}
    available = {path: bundled_member(path) for path in _CALC_PRIVATE_PATHS}
    for path, (size, digest) in available.items():
        try:
            actual = _read_signed_target(directory / path, size, has_previous_identity=False)
        except FileNotFoundError:
            private[path] = None
            continue
        if actual != (digest, size):
            raise ValueError('installed Calc-only files are unknown or mixed')
        private[path] = digest
    if before != _signed_disk_stamp(directory, footprint) or has_pending_native_update(directory):
        raise ValueError('shared directory changed while verifying components')

    existing = {**{path: digest for path, (_, digest) in shared.items()}, **private,
                SHARED_CATALOG_NAME: sha256(old_raw).hexdigest()}
    if supports_calc(previous):
        missing = {path: None for path, digest in private.items() if digest is None}
        # 缺失的专用件由本版随包清单核对，补件不改变已验共用版本。
        return SharedProxyUpdate(None, missing, None, {path: digest for path, digest in existing.items()
                                                        if digest is not None})

    raw = _packaged_catalog_bytes(source)
    if raw is None:
        raise ValueError('no approved newer UETools component set is packaged')
    selected = parse_verified_shared_market_offer(raw)
    next_approval = _authenticate(selected)
    if ((old.component_approval is not None and selected.component_approval is None)
            or bundle.native_capabilities <= previous.capabilities
            or selected.version_order <= old.version_order or not supports_calc(next_approval)
            or previous.protocol_version != next_approval.protocol_version
            or not previous.capabilities <= next_approval.capabilities
            or not previous.calc_builds <= next_approval.calc_builds
            or not previous.toolkit_builds <= next_approval.toolkit_builds
            or any(bundled_member(path) != selected.members[path] for path in selected.members)):
        raise ValueError('no newer approved set preserves both clients and matches packaged components')
    digest = sha256(raw).hexdigest()
    desired = {**{path: fact[1] for path, fact in selected.members.items()},
               **{path: fact[1] for path, fact in available.items()}, SHARED_CATALOG_NAME: digest}
    # 清单版不删除旧 .sig，也不为未改变的 DLL 发起写入。
    changes = {path: existing.get(path) for path, digest in desired.items() if digest != existing.get(path)}
    preserved = {path: fact for path, fact in existing.items() if fact is not None and path not in changes}
    return SharedProxyUpdate(source, changes, digest, preserved)


def automatic_proxy_write_allowed(
    root: Path, directory: Path, bundle: NativePluginBundleInspection, deployment: NativePluginDeploymentInspection,
) -> bool | None:
    # True：允许写入；False：保留不可核验的现场；None：已兼容，无须写入。
    try:
        update = prepare_shared_proxy_update(root, directory, bundle)
    except (OSError, ValueError):
        return False
    if update is not None and update.previous_files is not None:
        return True if update.changes_files else None
    return automatic_deployment_files_ok(deployment, layout=bundle.layout)


def _packaged_catalog_bytes(source: Path) -> bytes | None:
    try:
        return read_bounded_proof_file(source, limit=MAX_MARKET_CATALOG)
    except FileNotFoundError:
        return None


def _runtime_desktop_executable() -> Path | None:
    # 源码运行时的 python.exe 不是签名证明里审核的 Calc 成品。
    return Path(sys.executable) if getattr(sys, 'frozen', False) and sys.executable else None


def _executable_metadata(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_mode, getattr(info, 'st_file_attributes', 0))


def _runtime_stamp(
    directory: Path, executables: tuple[Path, Path],
) -> tuple[_SignedDiskStamp, tuple[int, ...], tuple[int, ...]] | None:
    try:
        signed_layout = _signed_disk_stamp(directory, _RUNTIME_WATCH_PATHS)
        return None if signed_layout is None else (signed_layout, _executable_metadata(executables[0]),
                                                   _executable_metadata(executables[1]))
    except OSError:
        return None


def shared_runtime_snapshot_current(
    owned: NativePluginDeploymentInspection | None, shared: SharedRuntimeObservation | None,
) -> bool:
    return deployed_signed_snapshot_current(owned) and (
        shared is None or (
            shared.stamp is not None and shared.stamp == _runtime_stamp(shared.game_directory, shared.executables)
        )
    )


def observe_runtime_shared_catalog(
    owned: NativePluginDeploymentInspection | None, bundle: NativePluginBundleInspection,
) -> SharedRuntimeObservation | None:
    """只给 D3D 文件状态提供证明，不产生归属、加载、管道或业务就绪结论。"""
    if (owned is None or owned.files_compatible or bundle.layout != SPLIT_PLUGIN_LAYOUT
            or not bundle.ready or owned.game_directory is None):
        return None
    desktop = _runtime_desktop_executable()
    if desktop is None or not desktop.is_absolute():
        return None
    if (role := bundle.roles.get('core')) is None or not (core_hash := bundle.files.get(role)):
        return None
    # 与组合根启动原生 Core 共用同一已验清单角色，环境变量中的其他 Core 不参与。
    core = bundle.manifest_path.parent / role
    directory, paths = owned.game_directory, (desktop, core)
    stamp = _runtime_stamp(directory, paths)
    reusable = calc_files_ready = False
    if stamp is not None and not stamp[0].name_conflicts:
        try:
            inspect_shared_catalogs_in_directory(
                directory, bundle, calc_client=(__version__, desktop, core), expected_calc_core_sha256=core_hash,
            )
            reusable = True
            # Calc 独有组件另做核对；只读预览不会补装。
            private = tuple(owned.files.get(path) for path in _CALC_PRIVATE_PATHS)
            layout = owned.signature_layout_stamp
            if layout is not None and not layout.name_conflicts.intersection(_CALC_PRIVATE_PATHS):
                calc_files_ready = all(item is not None and item.matches_bundle for item in private) and (
                    deployed_signed_snapshot_current(owned)
                )
        except (OSError, ValueError):
            pass
    # 核对期间可执行文件、凭据或实际组件发生变化时，丢掉结论并允许下一轮重查。
    if stamp != _runtime_stamp(directory, paths):
        stamp, reusable, calc_files_ready = None, False, False
    return SharedRuntimeObservation(directory, paths, stamp, reusable, calc_files_ready)
