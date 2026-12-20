# 为 Loader 专用运行目录核对随附件或同一份已签共用清单。
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path

from src.domain.localization.catalog import TextCatalog, localized_text
from src.integrations.components.native_plugin_bundle import (
    HOT_PLUGIN_LAYOUTS, NATIVE_PLUGIN_DEPLOYMENT_PATHS, SPLIT_PLUGIN_LAYOUT,
    SHARED_SIDECAR_ROLES, TOOLKIT_ROLE, NativePluginBundleInspection, inspect_native_plugin_bundle,
)
from src.integrations.components._calc_private_manifest import CALC_PRIVATE_MANIFEST_ROLE
from src.integrations.components.inspection import (
    _read_signed_target, matches_native_predecessor_projection, toolkit_directory_clear, toolkit_directory_issue,
)
from src.integrations.components.shared_catalog_discovery import (
    SHARED_CATALOG_NAME, SharedProxyUpdate, UnverifiedSharedBuild, prepare_shared_proxy_update,
)
from src.integrations.components.native_files import (
    NativeComponentExistingSetUnverified, NativeComponentFilesDeployment, deploy_native_component_files,
)
from src.integrations.runtime.operation_guard import require_operation
from src.integrations.components.environment import EquipmentPluginDeploymentError, game_process_running

NATIVE_LOADER_COMPONENT_ROLES = ('capture_plugin',)
NATIVE_LOADER_PAYLOAD_RELATIVE_PATH = NATIVE_PLUGIN_DEPLOYMENT_PATHS['capture_plugin']


def native_loader_payload_relative(bundle: NativePluginBundleInspection) -> str:
    return 'd3d12.dll' if bundle.layout in HOT_PLUGIN_LAYOUTS else NATIVE_LOADER_PAYLOAD_RELATIVE_PATH


def _roles(bundle) -> tuple[str, ...]:
    # 宿主布局消费完整角色集；旧采集布局只准备 capture，不借用游戏目录事实。
    return tuple(bundle.deployment_paths) if bundle.layout in HOT_PLUGIN_LAYOUTS else NATIVE_LOADER_COMPONENT_ROLES


@dataclass(frozen=True)
class NativeLoaderWorkspaceInspection:
    workspace_path: Path
    managed_files: dict[str, str]
    issues: tuple[str, ...]
    loader_missing: bool = False
    shared_unverified: bool = False

    @property
    def readiness(self) -> bool | None:
        return None if self.shared_unverified else self.files_compatible

    @property
    def files_compatible(self) -> bool:
        # 专用目录字节匹配不等于连接、能力或业务快照已就绪。
        return not self.issues and not self.loader_missing and not self.shared_unverified


def _catalog_exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _workspace_mismatch(text_catalog: TextCatalog | None, relative: str) -> str:
    return localized_text(
        text_catalog,
        'integration.loader_workspace.issue.component_mismatch',
        'Loader 运行目录组件不匹配：{relative}',
        relative=relative,
    )


def _bundled_overlay_exists(root: Path, bundle: NativePluginBundleInspection) -> bool:
    return TOOLKIT_ROLE in bundle.roles or _catalog_exists((root / bundle.roles['host']).parent / SHARED_CATALOG_NAME)


def _managed_shared_files(shared: SharedProxyUpdate) -> dict[str, str]:
    # 清单只负责识别；不把它或没有参与验签的历史旁签登记为写入件。
    return {name: digest for name, digest in shared.preserved_files.items() if name != SHARED_CATALOG_NAME}


def inspect_native_loader_workspace(
    *, application_root, workspace_path, text_catalog: TextCatalog | None = None,
    bundle_inspection: NativePluginBundleInspection | None = None,
) -> NativeLoaderWorkspaceInspection:
    root, directory = Path(application_root).resolve(), Path(workspace_path).resolve()
    bundle = (
        bundle_inspection
        if bundle_inspection is not None and getattr(bundle_inspection, "loader_checked", True)
        else inspect_native_plugin_bundle(root, text_catalog=text_catalog, include_loader=True)
    )
    if not bundle.ready:
        return NativeLoaderWorkspaceInspection(directory, {}, tuple(bundle.issues))
    if not bundle.loader_ready:
        return NativeLoaderWorkspaceInspection(directory, {}, tuple(bundle.loader_issues), loader_missing=True)
    if bundle.layout == SPLIT_PLUGIN_LAYOUT:
        try:
            if TOOLKIT_ROLE in bundle.roles or _catalog_exists(directory / SHARED_CATALOG_NAME):
                shared = prepare_shared_proxy_update(root, directory, bundle)
                if shared is None or shared.previous_files is None:
                    raise ValueError('Loader shared manifest changed during inspection')
                issues = tuple(_workspace_mismatch(text_catalog, path) for path in sorted(shared.pending_dlls or shared.previous_files))
                return NativeLoaderWorkspaceInspection(directory, _managed_shared_files(shared), issues)
            if _bundled_overlay_exists(root, bundle):
                return NativeLoaderWorkspaceInspection(directory, {}, (_workspace_mismatch(text_catalog, "d3d12.dll / plugins" if TOOLKIT_ROLE in bundle.roles else SHARED_CATALOG_NAME),))
        except UnverifiedSharedBuild:
            issue = _workspace_mismatch(text_catalog, "d3d12.dll / plugins")
            return NativeLoaderWorkspaceInspection(directory, {}, (issue,), shared_unverified=True)
        except (OSError, ValueError):
            if TOOLKIT_ROLE in bundle.roles and directory.is_dir() and not toolkit_directory_clear(directory):
                return NativeLoaderWorkspaceInspection(directory, {}, (toolkit_directory_issue(text_catalog),))
            return NativeLoaderWorkspaceInspection(directory, {}, (_workspace_mismatch(text_catalog, "d3d12.dll / plugins" if TOOLKIT_ROLE in bundle.roles else SHARED_CATALOG_NAME),))
    expected = {bundle.deployment_paths[role]: bundle.files[bundle.roles[role]]
                for role in _roles(bundle)}
    issues = []
    for relative, digest in expected.items():
        target = directory / relative
        try:
            if target.is_symlink() or not target.resolve().is_relative_to(directory) or not target.is_file():
                issues.append(localized_text(
                    text_catalog,
                    'integration.loader_workspace.issue.missing_component',
                    'Loader 运行目录尚未准备组件：{relative}',
                    relative=relative,
                ))
                continue
            with target.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                    issues.append(localized_text(
                        text_catalog,
                        'integration.loader_workspace.issue.component_mismatch',
                        'Loader 运行目录组件不匹配：{relative}',
                        relative=relative,
                    ))
        except OSError:
            issues.append(localized_text(
                text_catalog,
                'integration.loader_workspace.issue.unreadable',
                '无法读取 Loader 运行目录组件：{relative}',
                relative=relative,
            ))
    return NativeLoaderWorkspaceInspection(directory, expected, tuple(issues))


def prepare_native_loader_workspace(
    *, application_root, workspace_path, operation_guard, game_running,
    text_catalog: TextCatalog | None = None,
):
    require_operation(operation_guard, 'native_load')
    if (game_running or game_process_running)():
        raise EquipmentPluginDeploymentError('游戏未关闭，暂时不能更新 Loader 运行组件。请完全退出游戏后重试。')
    root, directory = Path(application_root).resolve(), Path(workspace_path).resolve()
    bundle = inspect_native_plugin_bundle(root)
    if bundle.ready and bundle.layout == SPLIT_PLUGIN_LAYOUT:
        try:
            if _bundled_overlay_exists(root, bundle) and not directory.exists():
                directory.mkdir(parents=True, exist_ok=True)
            shared = prepare_shared_proxy_update(root, directory, bundle, prefer_packaged_upgrade=True)
            first_slots = None
            if shared is not None and shared.previous_files is None:
                # 首次随包清单只允许空位或已经相等的字节；未知工作区内容不覆盖。
                first_slots = {}
                mismatched = False
                allow_reviewed_upgrade = CALC_PRIVATE_MANIFEST_ROLE in bundle.roles and bool(bundle.upgrade_from_sets)
                for role in _roles(bundle):
                    if role in SHARED_SIDECAR_ROLES:
                        continue
                    relative = bundle.deployment_paths[role]
                    path = directory / relative
                    if not _catalog_exists(path):
                        first_slots[relative] = None
                        continue
                    if path.is_symlink() or not path.resolve().is_relative_to(directory):
                        raise ValueError('shared Loader workspace contains a redirected member')
                    source = bundle.roles[role]
                    size, digest = bundle.file_sizes[source], bundle.files[source]
                    actual, actual_size = _read_signed_target(path, size, has_previous_identity=allow_reviewed_upgrade)
                    mismatched |= (actual, actual_size) != (digest, size)
                    first_slots[relative] = actual
                if mismatched:
                    # 已核对的发行前驱可以晋升；不只凭旧文件存在或部署目录名称覆盖。
                    observed = {name: value for name, value in first_slots.items() if value is not None}
                    if not allow_reviewed_upgrade or not any(
                        matches_native_predecessor_projection(directory, observed, first_slots.keys(), old)
                        for old in bundle.upgrade_from_sets
                    ):
                        raise ValueError('shared Loader workspace contains unknown bytes')
        except (OSError, ValueError) as error:
            if TOOLKIT_ROLE in bundle.roles and directory.is_dir() and not toolkit_directory_clear(directory):
                raise NativeComponentExistingSetUnverified(toolkit_directory_issue(text_catalog)) from error
            raise NativeComponentExistingSetUnverified(_workspace_mismatch(text_catalog, "d3d12.dll / plugins" if TOOLKIT_ROLE in bundle.roles else SHARED_CATALOG_NAME)) from error
        if shared is not None:
            if not shared.changes_files:
                return NativeComponentFilesDeployment(directory, None, _managed_shared_files(shared))
            prepared = deploy_native_component_files(
                application_root=root, directory_path=directory, operation_guard=operation_guard,
                game_running=game_running, shared_update=shared,
                expected_existing_files=first_slots if first_slots is not None else shared.previous_files,
            )
            return NativeComponentFilesDeployment(
                directory, prepared.backup_path, {**_managed_shared_files(shared), **prepared.managed_files},
            )
    current = inspect_native_loader_workspace(
        application_root=application_root, workspace_path=workspace_path,
        text_catalog=text_catalog, bundle_inspection=bundle,
    )
    if current.files_compatible:
        return NativeComponentFilesDeployment(current.workspace_path, None, current.managed_files)
    return deploy_native_component_files(
        application_root=application_root, directory_path=workspace_path,
        operation_guard=operation_guard, game_running=game_running,
        component_roles=_roles(bundle),
    )
