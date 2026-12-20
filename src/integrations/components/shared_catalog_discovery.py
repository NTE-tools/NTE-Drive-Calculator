# 四件按随包摘要复用；旧版独立核对原清单和签名。
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from src.integrations.components._calc_private_manifest import (
    CALC_PRIVATE_MANIFEST_LIMIT, CALC_PRIVATE_MANIFEST_NAME, CALC_PRIVATE_MANIFEST_ROLE,
    CALC_PRIVATE_PLUGIN_PATHS, private_manifest_details, authenticated_host_supports_private_manifest,
)
from src.integrations.components._component_records import MIN_PRIVATE_VERSIONS, MIN_SHARED_VERSIONS, encode_records
from src.integrations.components._shared_approval_binding import (
    CalcSharedManifest, _plain, authenticate_calc_shared_manifest,
    read_bounded_proof_file,
)
from src.integrations.components._shared_market_offer import (
    MAX_MARKET_CATALOG, _SHARED_DLL_NAMES,
)
from src.integrations.components.inspection import (
    NativePluginDeploymentInspection, _SignedDiskStamp, _read_signed_target, _signed_disk_stamp,
    automatic_deployment_files_ok, deployed_signed_snapshot_current, toolkit_directory_clear,
)
from src.integrations.components.native_plugin_bundle import (
    HUD_DEPLOYMENT_PATHS, PERFORMANCE_DEPLOYMENT_PATHS, SPLIT_PLUGIN_LAYOUT, NativePluginBundleInspection,
    TOOLKIT_ROLE,
)
from src.integrations.components.native_update_intent import has_pending_native_update


SHARED_CATALOG_NAME = '.nte-shared-market.json'
_CALC_PRIVATE_PATHS = (*HUD_DEPLOYMENT_PATHS.values(), *PERFORMANCE_DEPLOYMENT_PATHS.values())


def _calc_private_paths(bundle: NativePluginBundleInspection) -> tuple[str, ...]:
    if TOOLKIT_ROLE in bundle.roles:
        return ()
    if CALC_PRIVATE_MANIFEST_ROLE in bundle.roles:
        return (*CALC_PRIVATE_PLUGIN_PATHS, CALC_PRIVATE_MANIFEST_NAME)
    return _CALC_PRIVATE_PATHS


def _host_supports_delivery(directory: Path, bundle: NativePluginBundleInspection, manifest: CalcSharedManifest) -> bool:
    if CALC_PRIVATE_MANIFEST_ROLE not in bundle.roles:
        return True
    relative = 'd3d12.dll'
    return authenticated_host_supports_private_manifest(
        directory / relative, manifest.members[relative],
    )


def _matches_signed_targets(directory: Path, members: dict[str, tuple[int, str]]) -> bool:
    try:
        return all(
            _read_signed_target(directory / path, size, has_previous_identity=False) == (digest, size)
            for path, (size, digest) in members.items()
        )
    except OSError:
        return False


_SHARED_DLL_PATHS = tuple(sorted(_SHARED_DLL_NAMES))
_RUNTIME_WATCH_PATHS = (*_SHARED_DLL_PATHS, SHARED_CATALOG_NAME)


def _supports_calc(manifest: CalcSharedManifest, bundle: NativePluginBundleInspection) -> bool:
    minimums = MIN_SHARED_VERSIONS
    versions_ok = all(r.meets(minimums[k]) for k, r in manifest.records.items())
    return (versions_ok
            and manifest.protocol_version == bundle.capture_protocol_version
            and bundle.native_capabilities <= manifest.capabilities)


def inspect_calc_shared_directory(directory: Path, bundle: NativePluginBundleInspection) -> CalcSharedManifest:
    """只用于旧版带清单的目录；四件版不从遗留声明取得能力。"""
    if TOOLKIT_ROLE in bundle.roles:
        raise ValueError("legacy manifest not applicable")
    _plain(directory, directory=True)
    if not bundle.ready or bundle.layout != SPLIT_PLUGIN_LAYOUT or bundle.capture_protocol_version is None:
        raise ValueError('signed Calc baseline is not available')
    before = _signed_disk_stamp(directory, _RUNTIME_WATCH_PATHS)
    if before is None or before.name_conflicts or has_pending_native_update(directory):
        raise ValueError('shared component directory is not stable and canonical')
    raw = read_bounded_proof_file(directory / SHARED_CATALOG_NAME, limit=MAX_MARKET_CATALOG)
    manifest = authenticate_calc_shared_manifest(raw)
    if not _supports_calc(manifest, bundle) or not _host_supports_delivery(directory, bundle, manifest):
        raise ValueError('signed component manifest does not cover the Calc capabilities or interface')
    if not _matches_signed_targets(directory, dict(manifest.members)):
        raise ValueError('actual DLLs do not match the signed Calc shared manifest')
    if before != _signed_disk_stamp(directory, _RUNTIME_WATCH_PATHS) or has_pending_native_update(directory):
        raise ValueError('shared directory changed while verifying components')
    return manifest


@dataclass(frozen=True)
class SharedRuntimeObservation:
    game_directory: Path
    stamp: _SignedDiskStamp | None
    reusable: bool
    calc_files_ready: bool


@dataclass(frozen=True)
class SharedProxyUpdate:
    source: Path | bytes | None
    previous_files: dict[str, str | None] | None  # None 时沿用已有整包部署门禁。
    selected_manifest_sha256: str | None
    preserved_files: dict[str, str]
    waits_for_version_confirmation: bool = False
    verified: dict[str, tuple[int, str]] = field(default_factory=dict)
    pending_dlls: frozenset[str] = frozenset()

    @property
    def changes_files(self) -> bool:
        return self.previous_files is None or bool(self.previous_files)


def _packaged_shared_catalog(root: Path, bundle: NativePluginBundleInspection) -> Path:
    return (root / bundle.roles['host']).parent / SHARED_CATALOG_NAME


def shared_proxy_package_changes(
    root: Path, bundle: NativePluginBundleInspection, directory: Path, *, prefer_packaged_upgrade: bool = False,
) -> bool:
    try:
        update = prepare_shared_proxy_update(root, directory, bundle, prefer_packaged_upgrade=prefer_packaged_upgrade)
        return update is not None and update.changes_files
    except (OSError, ValueError):
        # 有清单但核对失败，交由已有部署门禁报告，不能误报已就绪。
        return True


class UnverifiedSharedBuild(ValueError):
    """共用件不在本包的已核验范围内；不能据此判断其来源、版本新旧或接口能力。"""


def _toolkit_update(directory: Path, bundle: NativePluginBundleInspection) -> SharedProxyUpdate:
    before = _signed_disk_stamp(directory, _SHARED_DLL_PATHS)
    if (before is None or before.name_conflicts or has_pending_native_update(directory)
            or not toolkit_directory_clear(directory)):
        raise ValueError("unsafe toolkit layout")
    changes: dict[str, str | None] = {}
    unknown = []
    verified = {}
    for role, name in bundle.deployment_paths.items():
        target = directory / name
        try:
            digest, size = _read_signed_target(target, None, has_previous_identity=True)
        except FileNotFoundError:
            changes[name] = None
            continue
        if not digest or not size:
            raise ValueError(name)
        source = bundle.roles[role]
        packaged = (bundle.file_sizes[source], bundle.files[source])
        if (size, digest) != packaged:
            # 仅允许同一槽位明确记录的旧文件进入升级确认，不推断未知构建的新旧。
            # 存在 DPS 回执时，仍允许按 upgrade_from 升级这四个共用 DLL；不改动回执及 DPS 其他插件或配置。
            known = digest in bundle.upgrade_from.get(name, ())
            if not known:
                unknown.append(name)
            changes[name] = digest
            continue
        verified[name] = (size, digest)
    if (before != _signed_disk_stamp(directory, _SHARED_DLL_PATHS) or has_pending_native_update(directory)
            or not toolkit_directory_clear(directory)):
        raise ValueError("toolkit changed during inspection")
    if unknown:
        # 缺件仍按缺件处理，整套存在但版本未核验才进入待核对状态。
        error = ValueError if None in changes.values() else UnverifiedSharedBuild
        raise error("unknown component: " + unknown[0])
    return SharedProxyUpdate(
        None, changes, None, {k: v[1] for k, v in verified.items()},
        waits_for_version_confirmation=any(changes.values()), verified=verified, pending_dlls=frozenset(changes),
    )


def prepare_shared_proxy_update(
    root: Path, directory: Path, bundle: NativePluginBundleInspection, *, prefer_packaged_upgrade: bool = False,
) -> SharedProxyUpdate | None:
    # 四件模式只按已核验的随包文件判断，不根据日期或文件名推测版本。
    if not bundle.ready or bundle.layout != SPLIT_PLUGIN_LAYOUT:
        return None
    if TOOLKIT_ROLE in bundle.roles:
        return _toolkit_update(directory, bundle)
    source = _packaged_shared_catalog(root, bundle)
    source_dir = source.parent
    catalog = directory / SHARED_CATALOG_NAME
    private_paths = _calc_private_paths(bundle)
    footprint = (*_RUNTIME_WATCH_PATHS, *private_paths)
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

    deploy_roles = {path: role for role, path in bundle.deployment_paths.items()}

    def bundled_member(path: str) -> tuple[int, str]:
        role = deploy_roles.get(path)
        if role is None:
            raise ValueError('packaged files do not cover the signed shared projection')
        relative = bundle.roles[role]
        return _plain(root / relative).st_size, bundle.files[relative]

    def packaged_manifest(data: bytes) -> CalcSharedManifest:
        selected = authenticate_calc_shared_manifest(data)
        if (not _supports_calc(selected, bundle)
                or not _host_supports_delivery(source_dir, bundle, selected)
                or any(bundled_member(k) != v for k, v in selected.members.items())):
            raise ValueError('invalid packaged component set')
        return selected

    if old_raw is None:
        selected = packaged_manifest(raw)
        installed = before.members_present(footprint)
        if (not bundle.individual_private_proofs or CALC_PRIVATE_MANIFEST_NAME not in installed
                or not installed.isdisjoint(_SHARED_DLL_PATHS)):
            return SharedProxyUpdate(source, None, sha256(raw).hexdigest(), {})
        # 共用件全部为空时，随包证明只定义空位；剩下的专用件必须通过自己的清单核验。
        previous = selected
    else:
        previous = authenticate_calc_shared_manifest(old_raw)
    shared = dict(previous.members)
    # 只把确实不存在的文件当空位；无权限、重定向和字节不符都不授权替换。
    existing: dict[str, str | None] = {
        SHARED_CATALOG_NAME: sha256(old_raw).hexdigest() if old_raw is not None else None,
    }
    missing = set()
    for path, (size, digest) in shared.items():
        try:
            actual = _read_signed_target(directory / path, size, has_previous_identity=False)
        except FileNotFoundError:
            missing.add(path)
            existing[path] = None
            continue
        if old_raw is None or actual != (digest, size):
            raise ValueError('installed files do not match the signed shared projection')
        existing[path] = digest

    private: dict[str, str | None] = {}
    available = {path: bundled_member(path) for path in private_paths}
    private_records = {}
    signed_private = available
    if CALC_PRIVATE_MANIFEST_NAME in available:
        try:
            installed_proof = read_bounded_proof_file(directory / CALC_PRIVATE_MANIFEST_NAME,
                                                      limit=CALC_PRIVATE_MANIFEST_LIMIT)
        except FileNotFoundError:
            installed_proof = None
        if installed_proof is not None:
            signed_private, private_records = private_manifest_details(installed_proof)
            signed_private[CALC_PRIVATE_MANIFEST_NAME] = (len(installed_proof), sha256(installed_proof).hexdigest())
    for path, (size, digest) in signed_private.items():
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

    existing.update(private)
    private_old = {k for k, record in private_records.items()
                   if private[k] is not None and not record.meets(MIN_PRIVATE_VERSIONS[k])}
    changes = {k: private[k] for k, (_, digest) in available.items() if private[k] != digest}
    if private_records and not private_old and not prefer_packaged_upgrade and all(private.values()):
        changes.clear()
    if private_old and (not bundle.individual_private_proofs or CALC_PRIVATE_MANIFEST_NAME not in changes):
        raise ValueError('no valid private upgrade')
    wait = bool(private_old)
    # 专用件部署时随包覆盖；检测计数只包含缺失、过旧的 DLL。
    pending = missing | private_old | {k for k in changes if k.endswith('.dll')
                                       and (not private_records or private[k] is None)}
    verified = {**shared, **signed_private}
    catalog_source = catalog_digest = None
    host_ok = 'd3d12.dll' not in missing and _host_supports_delivery(directory, bundle, previous)
    if missing or not _supports_calc(previous, bundle) or not host_ok:
        if old_raw is not None:
            raw = _packaged_catalog_bytes(source)
            if raw is None:
                raise ValueError('missing approved component files')
            selected = packaged_manifest(raw)
        else:
            # 仅余专用清单：首次核对已读取随包清单，直接沿用同一份内容。
            selected = previous
        minimums = MIN_SHARED_VERSIONS
        stale = {k for k, r in previous.records.items() if not r.meets(minimums[k])}
        if not host_ok and 'd3d12.dll' not in missing | stale:
            raise ValueError('installed host does not support component signatures')
        if not stale and not missing:
            raise ValueError('current component records do not support this interface')
        # 逐件保留对应的清单原文，不用随包哈希替代已装组件的哈希。
        chosen = dict(previous.records)
        for k in missing | stale:
            chosen[k] = selected.records[k]
        if chosen != selected.records:
            raw = encode_records(chosen, shared=True)
            selected = authenticate_calc_shared_manifest(raw)
            source = raw
        if not _supports_calc(selected, bundle):
            raise ValueError('merged records do not cover required capabilities')
        pending.update(stale)
        wait |= bool(stale - missing)
        if (previous.protocol_version != selected.protocol_version
                or (missing != shared.keys() and not previous.capabilities <= selected.capabilities)):
            raise ValueError('deployment would drop installed capabilities')
        changes.update({k: existing[k] for k, (_, digest) in selected.members.items() if existing[k] != digest})
        if old_raw != raw:
            catalog_source, catalog_digest = source, sha256(raw).hexdigest()
            changes[SHARED_CATALOG_NAME] = existing[SHARED_CATALOG_NAME]
    preserved = {k: v for k, v in existing.items() if v is not None and k not in changes}
    pending.update(k for k in changes if k in shared)
    return SharedProxyUpdate(
        catalog_source, changes, catalog_digest, preserved, waits_for_version_confirmation=wait,
        verified={k: v for k, v in verified.items() if existing[k] and k not in pending
                  and (k in preserved or k in private_records)},
        pending_dlls=frozenset(pending),
    )


def shared_version_upgrade_pending(
    root: Path, directory: Path, bundle: NativePluginBundleInspection,
) -> bool:
    """仅对可核验、可原地升级的旧组件，等待现有部署引导里的手动确认。"""
    try:
        update = prepare_shared_proxy_update(root, directory, bundle)
    except (OSError, ValueError):
        return False
    return update is not None and update.waits_for_version_confirmation


def automatic_proxy_write_allowed(
    root: Path, directory: Path, bundle: NativePluginBundleInspection, deployment: NativePluginDeploymentInspection,
) -> bool | None:
    # True：允许写入；False：保留不可核验的现场；None：不自动写入（已兼容或等待引导确认）。
    try:
        update = prepare_shared_proxy_update(root, directory, bundle)
    except (OSError, ValueError):
        return False
    if update is not None and update.previous_files is not None:
        return True if update.changes_files and not update.waits_for_version_confirmation else None
    return automatic_deployment_files_ok(deployment, layout=bundle.layout)


def _packaged_catalog_bytes(source: Path) -> bytes | None:
    try:
        return read_bounded_proof_file(source, limit=MAX_MARKET_CATALOG)
    except FileNotFoundError:
        return None


def shared_runtime_snapshot_current(
    owned: NativePluginDeploymentInspection | None, shared: SharedRuntimeObservation | None,
) -> bool:
    return deployed_signed_snapshot_current(owned) and (
        shared is None or (
            shared.stamp is not None and shared.stamp == _signed_disk_stamp(shared.game_directory, _RUNTIME_WATCH_PATHS)
        )
    )


def observe_runtime_shared_catalog(
    owned: NativePluginDeploymentInspection | None, bundle: NativePluginBundleInspection,
) -> SharedRuntimeObservation | None:
    """只给 D3D 文件状态提供证明，不产生归属、加载、管道或业务就绪结论。"""
    if (owned is None or owned.files_compatible or bundle.layout != SPLIT_PLUGIN_LAYOUT
            or not bundle.ready or owned.game_directory is None):
        return None
    directory = owned.game_directory
    stamp = _signed_disk_stamp(directory, _RUNTIME_WATCH_PATHS)
    reusable = calc_files_ready = False
    if stamp is not None and not stamp.name_conflicts:
        try:
            # 同一次文件检查已经验过同一整包要求时，只复核目录戳，不再读取四个 DLL。
            current = deployed_signed_snapshot_current(owned)
            if owned.shared_verified_against is not bundle or not current:
                inspect_calc_shared_directory(directory, bundle)
            reusable = True
            # Calc 独有组件另做核对；只读预览不会补装。
            private_paths = _calc_private_paths(bundle)
            layout = owned.signature_layout_stamp
            if layout is not None and not layout.name_conflicts.intersection(private_paths):
                calc_files_ready = current and owned.runtime_files_compatible
        except (OSError, ValueError):
            pass
    if stamp != _signed_disk_stamp(directory, _RUNTIME_WATCH_PATHS):
        stamp, reusable, calc_files_ready = None, False, False
    return SharedRuntimeObservation(directory, stamp, reusable, calc_files_ready)
