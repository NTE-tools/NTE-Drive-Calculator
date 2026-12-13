# 执行原生组件冷部署、热更新与固定文件清理；各事务保持独立恢复边界。
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from collections.abc import Collection, Mapping
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Callable

from src.domain.localization.catalog import localized_text
from src.integrations.components._cleanup_file_pin import pin_cleanup_target
from src.integrations.components.shared_catalog_discovery import (
    SHARED_CATALOG_NAME, SharedProxyUpdate, prepare_shared_proxy_update,
)
from src.integrations.components.inspection import (
    automatic_deployment_files_ok, inspect_deployed_native_plugin, signed_layout_conflicts, toolkit_directory_clear,
    toolkit_directory_issue,
)
from src.integrations.components._calc_private_manifest import CALC_PRIVATE_MANIFEST_NAME
from src.integrations.components.native_plugin_bundle import (
    HOT_PLUGIN_LAYOUTS, NATIVE_PLUGIN_DEPLOYMENT_PATHS, HOT_PLUGIN_DEPLOYMENT_PATHS, PERFORMANCE_DEPLOYMENT_PATHS, HUD_DEPLOYMENT_PATHS, TRAINING_DEPLOYMENT_PATHS,
    SHARED_SIDECAR_ROLES, SPLIT_PLUGIN_LAYOUT, TOOLKIT_PATHS, TOOLKIT_ROLE, inspect_native_plugin_bundle,
)
from src.integrations.components.native_update_intent import (
    BACKUP_PREFIX, INTENT_FILE, NativeDirectoryBusy, has_pending_native_update, native_directory_busy_detail,
    native_directory_lease, native_update_pending_detail, write_native_update_intent,
)
from src.integrations.runtime.operation_guard import require_operation
from src.integrations.components.legacy_game_proxy import remove_legacy_game_proxy
from src.integrations.components.environment import (
    EquipmentPluginDeploymentError,
    GAME_EXECUTABLE_NAME, game_executable, game_process_running,
)


_GAME_CLEANUP_PATHS = frozenset((*NATIVE_PLUGIN_DEPLOYMENT_PATHS.values(), *HOT_PLUGIN_DEPLOYMENT_PATHS.values(),
                                 *PERFORMANCE_DEPLOYMENT_PATHS.values(), *HUD_DEPLOYMENT_PATHS.values(),
                                 *TRAINING_DEPLOYMENT_PATHS.values(), CALC_PRIVATE_MANIFEST_NAME))


@dataclass(frozen=True)
class NativePluginDeployment:
    game_executable: Path
    target_path: Path
    deployed_sha256: str
    workspace_path: Path
    backup_path: Path | None
    managed_files: dict[str, str]
    loading_method: str = 'native-capture'
    deployment_layout: str = 'native-capture-v1'


class PluginDeploymentPendingCleanup(EquipmentPluginDeploymentError):
    """保留本次部分写入事实，交由退出后的清理 owner 接管。"""
    def __init__(self, message: str, *, deployment: NativePluginDeployment):
        super().__init__(message)
        self.deployment = deployment


class NativeComponentGameExitRequired(EquipmentPluginDeploymentError):
    """只携带可展示的游戏退出等待原因，不包含底层异常。"""


class NativeComponentExistingSetUnverified(EquipmentPluginDeploymentError):
    """手动确认并不授权认领未核验的签名组件。"""


@dataclass(frozen=True)
class NativePluginCleanupResult:
    status: str
    detail: str


@dataclass(frozen=True)
class NativeComponentFilesDeployment:
    directory: Path
    backup_path: Path | None
    managed_files: dict[str, str]


class NativeComponentFilesPendingCleanup(EquipmentPluginDeploymentError):
    def __init__(self, message: str, *, deployment: NativeComponentFilesDeployment):
        super().__init__(message)
        self.deployment = deployment


def _digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _target(directory: Path, relative: str) -> Path:
    if relative not in _GAME_CLEANUP_PATHS:
        raise EquipmentPluginDeploymentError('组件记录包含正式布局之外的文件。')
    target = directory / relative
    if target.is_symlink() or not target.resolve().is_relative_to(directory):
        raise EquipmentPluginDeploymentError('组件目标不是可管理的游戏目录普通文件。')
    if target.exists() and not target.is_file():
        raise EquipmentPluginDeploymentError('组件目标位置不是普通文件。')
    return target


def _manual_cleanup_target(directory: Path, relative: str) -> Path:
    target = _target(directory, relative)
    try:
        if target.parent != directory:
            parent = target.parent.lstat()
            if (not stat.S_ISDIR(parent.st_mode)
                    or getattr(parent, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
                raise EquipmentPluginDeploymentError('组件目标不是可管理的游戏目录普通文件。')
        info = target.lstat()
    except FileNotFoundError:
        return target
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
        raise EquipmentPluginDeploymentError('组件目标不是可管理的游戏目录普通文件。')
    return target


def _replace_file(
    source: Path | bytes, target: Path, digest: str, require_idle, *,
    suffix: str, expected_target: str | None, create_only: bool = False,
    before_commit: Callable[[], None] | None = None,
) -> None:
    require_idle()
    # 同目录暂存只保障单文件替换；是否恢复旧件由上层事务决定。
    descriptor, temporary_name = tempfile.mkstemp(prefix='.nte-deploy-', suffix=suffix, dir=target.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    failure = None
    try:
        if isinstance(source, bytes):
            temporary.write_bytes(source)
        else:
            shutil.copy2(source, temporary)
        if _digest(temporary) != digest:
            raise EquipmentPluginDeploymentError('组件临时文件校验失败，未替换目标文件。')
        require_idle()
        if before_commit is not None:
            before_commit()
            require_idle()
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise EquipmentPluginDeploymentError('组件目标在暂存期间改变类型，未覆盖现场文件。')
        current = _digest(target) if target.exists() else None
        if current != expected_target:
            raise EquipmentPluginDeploymentError('组件目标在暂存期间发生变化，未覆盖现场文件。')
        if create_only:
            # 目标是在预检时确认的空位；系统提交也须拒绝后来出现的同名文件。
            if os.name == 'nt':
                os.rename(temporary, target)
            else:
                os.link(temporary, target)
        else:
            os.replace(temporary, target)
    except Exception as error:
        failure = error
        if isinstance(error, OSError) and getattr(error, 'winerror', None) in {225, 226}:
            raise EquipmentPluginDeploymentError(
                f'Windows 安全防护阻止部署 {target.name}，请查看系统保护历史并核查组件来源。'
            ) from error  # ui-text: internal
        if isinstance(error, FileNotFoundError):
            raise EquipmentPluginDeploymentError(
                f'部署 {target.name} 时文件消失，写入结果无法核验；请检查系统保护历史和文件占用情况。'
            ) from error  # ui-text: internal
        raise
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            if failure is None:
                raise  # 暂存清理也失败时，保留更早的部署异常。


def _unknown_component_detail(relative: str) -> str:
    return localized_text(
        None, 'integration.native_cleanup.unknown_file',
        '未能核验游戏目录中的 {relative}，已保留现场文件。', relative=relative,
    )


def _require_signed_layout_paths(directory: Path, paths: Collection[str]) -> None:
    conflicts = signed_layout_conflicts(directory, paths)
    if conflicts:
        raise EquipmentPluginDeploymentError(_unknown_component_detail(min(conflicts)))


def _cold_deploy_target(directory: Path, relative: str) -> Path:
    if relative != SHARED_CATALOG_NAME:
        return _manual_cleanup_target(directory, relative)
    target = directory / relative
    try:
        info = target.lstat()
    except FileNotFoundError:
        return target
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
        raise EquipmentPluginDeploymentError(_unknown_component_detail(relative))
    return target


def _verify_signed_footprint(
    directory: Path, expected: Mapping[str, str | None], *, canonical_paths: Collection[str] | None = None,
) -> None:
    _require_signed_layout_paths(directory, expected if canonical_paths is None else canonical_paths)
    for relative, digest in expected.items():
        target = _cold_deploy_target(directory, relative)
        if (_digest(target) if target.exists() else None) != digest:
            raise EquipmentPluginDeploymentError('组件写入后校验失败。')


def deploy_native_component_files(
    *, application_root: str | Path, directory_path: str | Path,
    operation_guard: Callable[[str], None] | None,
    game_running: Callable[[], bool | None] | None = None,
    component_roles: tuple[str, ...] | None = None,
    expected_existing_files: Mapping[str, str | None] | None = None,
    cleanup_legacy_proxy: bool = False,
    game_executable_file: Path | None = None,
    deployment_record: Mapping[str, object] | None = None,
    shared_update: SharedProxyUpdate | None = None,
) -> NativeComponentFilesDeployment:
    probe = game_running or game_process_running
    frozen_signed = False

    def require_idle() -> None:
        require_operation(operation_guard, 'native_load')
        running = probe()
        if running:
            raise NativeComponentGameExitRequired('游戏正在运行，整套组件部署需等待游戏完全退出。')
        if frozen_signed and running is not False:
            raise NativeComponentGameExitRequired('尚未确认游戏已退出，已停止部署整套组件。')

    require_idle()
    root = Path(application_root).expanduser().resolve()
    bundle = inspect_native_plugin_bundle(root)
    if not bundle.ready:
        raise EquipmentPluginDeploymentError('；'.join(bundle.issues))
    directory = Path(directory_path).expanduser().resolve()
    if has_pending_native_update(directory):
        raise EquipmentPluginDeploymentError(native_update_pending_detail(directory))
    paths = bundle.deployment_paths
    if TOOLKIT_ROLE in bundle.roles and shared_update is None:
        raise NativeComponentExistingSetUnverified(_unknown_component_detail("d3d12.dll / plugins" if TOOLKIT_ROLE in bundle.roles else SHARED_CATALOG_NAME))
    # 手动部署也有整套回退责任；退役旧入口的选项不改变签名文件的事务边界。
    frozen_signed = (
        component_roles is None and bundle.layout == SPLIT_PLUGIN_LAYOUT
        and (game_executable_file is not None or expected_existing_files is not None)
    )
    if shared_update is not None:
        if shared_update.previous_files is None:
            # 清单首装不写旧共用旁签，现场同名旁签也不归本次部署接管。
            component_roles = tuple(role for role in paths if role not in SHARED_SIDECAR_ROLES
                                    and (component_roles is None or role in component_roles))
            if expected_existing_files is not None:
                selected_paths = {paths[role] for role in component_roles}
                expected_existing_files = {path: digest for path, digest in expected_existing_files.items()
                                           if path in selected_paths}
                expected_existing_files[SHARED_CATALOG_NAME] = None
        else:
            component_roles = tuple(role for role in paths if paths[role] in shared_update.previous_files)
            expected_existing_files = shared_update.previous_files
        cleanup_legacy_proxy = False
    component_roles = tuple(paths) if component_roles is None else component_roles
    if ((not component_roles and shared_update is None) or len(set(component_roles)) != len(component_roles)
            or any(role not in paths for role in component_roles)):
        raise EquipmentPluginDeploymentError('部署请求包含无效的采集组件角色。')
    # 插件与签名先部署，宿主入口最后提交，避免入口指向未完成的组件集。
    order = tuple(role for role in paths if role != 'host' and role in component_roles)
    if 'host' in component_roles:
        order += ('host',)
    sources, targets, expected = {}, {}, {}
    for role in order:
        relative = paths[role]
        source = root / bundle.roles[role]
        target = _target(directory, relative)
        if source.resolve() == target.resolve():
            raise EquipmentPluginDeploymentError('随附组件与游戏部署位置相同，无法建立部署事务。')
        sources[relative], targets[relative] = source, target
        expected[relative] = bundle.files[bundle.roles[role]]
    if shared_update is not None and shared_update.source is not None:
        sources[SHARED_CATALOG_NAME] = shared_update.source
        targets[SHARED_CATALOG_NAME] = _cold_deploy_target(directory, SHARED_CATALOG_NAME)
        assert shared_update.selected_manifest_sha256 is not None
        expected[SHARED_CATALOG_NAME] = shared_update.selected_manifest_sha256
    if expected_existing_files is not None:
        if set(expected_existing_files) != set(targets):
            raise EquipmentPluginDeploymentError('自动部署缺少完整的目标文件核对记录。')
        for relative, target in targets.items():
            previous = _digest(target) if target.exists() else None
            if previous != expected_existing_files[relative]:
                raise EquipmentPluginDeploymentError('组件目标在自动检测后发生变化，未覆盖现场文件。')
    require_idle()
    for relative, source in sources.items():
        require_idle()
        digest = hashlib.sha256(source).hexdigest() if isinstance(source, bytes) else _digest(source)
        if digest != expected[relative]:
            raise EquipmentPluginDeploymentError('随附组件在部署前发生变化，已停止部署。')
    host_relative = paths['host']
    preserved = shared_update.preserved_files if shared_update is not None else {}
    expected_plugins = {**preserved, **{name: digest for name, digest in expected.items()
                                      if name not in {host_relative, SHARED_CATALOG_NAME}}}
    originals: dict[str, str | None] = {}
    written: dict[str, str] = {}
    backup_root: Path | None = None
    marker: Path | None = None
    backups: dict[str, Path] = {}
    preserve_backup = False
    attempting: str | None = None

    def result(*, complete: bool = False) -> NativeComponentFilesDeployment:
        facts = expected if complete and frozen_signed else written
        return NativeComponentFilesDeployment(
            directory, backup_root if preserve_backup else None,
            {name: digest for name, digest in facts.items() if name != SHARED_CATALOG_NAME},
        )

    leases = ExitStack()
    try:
        if game_executable_file is not None or (directory / GAME_EXECUTABLE_NAME).is_file():
            # 完成只读检查后才创建跨客户端锁；整个写入与恢复共用同一租约。
            leases.enter_context(native_directory_lease(directory))
            if has_pending_native_update(directory):
                raise EquipmentPluginDeploymentError(native_update_pending_detail(directory))
        if frozen_signed:
            # Windows 能以另一种大小写打开同一文件；冻结字节前先核对目录中的实际名称。
            if TOOLKIT_ROLE in bundle.roles and not toolkit_directory_clear(directory):
                raise NativeComponentExistingSetUnverified(_unknown_component_detail("d3d12.dll / plugins" if TOOLKIT_ROLE in bundle.roles else SHARED_CATALOG_NAME))
            _require_signed_layout_paths(directory, targets)
            if preserved:
                _verify_signed_footprint(directory, preserved)
            if expected_existing_files is None and game_executable_file is not None:
                # 手动确认只允许执行，不能替代对旧套来源和现场字节的证明。
                require_idle()
                observed = inspect_deployed_native_plugin(
                    application_root=root, game_executable_path=game_executable_file,
                    deployment_record=deployment_record, bundle_inspection=bundle,
                )
                if observed.game_directory != directory or not automatic_deployment_files_ok(observed, layout=bundle.layout):
                    raise NativeComponentExistingSetUnverified('未能核验游戏目录里的现有组件，已保留现场文件。')
                expected_existing_files = {
                    name: item.sha256 if item.present else None for name, item in observed.files.items()
                }
                if shared_update is not None:
                    expected_existing_files[SHARED_CATALOG_NAME] = None
        for relative in sources:
            require_idle()
            target = targets[relative]
            previous = _digest(target) if target.exists() else None
            if expected_existing_files is not None and previous != expected_existing_files[relative]:
                raise EquipmentPluginDeploymentError('组件目标在自动检测后发生变化，未覆盖现场文件。')
            originals[relative] = previous
        if frozen_signed and shared_update is None and game_executable_file is not None and originals != expected:
            try:
                (directory / SHARED_CATALOG_NAME).lstat()
            except FileNotFoundError:
                pass
            else:
                # 清单只供识别，不授权替换已有共用组件。
                raise NativeComponentExistingSetUnverified(localized_text(
                    None, 'integration.native_cleanup.shared_catalog_unverified',
                    '游戏目录中有共用组件清单，已保留原文件。',
                ))
        if frozen_signed and originals != expected:
            # 即使没有旧件，首次写入前也要有记录，避免进程退出后把半套当成空位。
            backup_root = Path(tempfile.mkdtemp(prefix=BACKUP_PREFIX, dir=directory))
            for relative, previous in originals.items():
                if previous is None:
                    continue
                require_idle()
                backup = backup_root / relative
                backup.parent.mkdir(parents=True, exist_ok=True)
                backups[relative] = backup
                with _cold_deploy_target(directory, relative).open('rb') as source, backup.open('xb') as copy:
                    shutil.copyfileobj(source, copy)
                    copy.flush()
                    os.fsync(copy.fileno())
                if _digest(backup) != previous:
                    raise EquipmentPluginDeploymentError('组件目标在自动检测后发生变化，未覆盖现场文件。')
            require_idle()
            marker = backup_root / INTENT_FILE
            write_native_update_intent(marker, originals, expected)
        if cleanup_legacy_proxy and 'host' in order:
            remove_legacy_game_proxy(game_directory=directory, require_idle=require_idle)
        for relative, target in targets.items():
            require_idle()
            target = _cold_deploy_target(directory, relative) if frozen_signed else _target(directory, relative)
            previous = originals[relative]
            if (_digest(target) if target.exists() else None) != previous:
                raise EquipmentPluginDeploymentError('游戏目录组件在部署前发生变化，已停止部署。')
            if frozen_signed and previous == expected[relative]:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            attempting = relative
            _replace_file(
                sources[relative], target, expected[relative], require_idle, suffix='.new',
                expected_target=previous, create_only=frozen_signed and previous is None,
                before_commit=(lambda: _verify_signed_footprint(directory, expected_plugins, canonical_paths=targets.keys() | preserved.keys()))
                if frozen_signed and relative == host_relative else None,
            )
            written[relative] = expected[relative]
            attempting = None
            if _digest(target) != expected[relative]:
                raise EquipmentPluginDeploymentError('组件写入后校验失败。')
        require_idle()
        if frozen_signed:
            _verify_signed_footprint(directory, {**preserved, **expected})
        return result(complete=True)
    except Exception as error:
        if frozen_signed and attempting is not None:
            try:
                require_idle()
                target = _cold_deploy_target(directory, attempting)
                unchanged = (_digest(target) if target.exists() else None) == originals[attempting]
            except Exception:
                unchanged = False
            if not unchanged:
                # 系统未确认发布结果或空位被抢占时，不猜测归属，也不把已写前缀拆乱。
                preserve_backup = True
                raise NativeComponentFilesPendingCleanup(
                    native_update_pending_detail(), deployment=result(),
                ) from error
        if written:
            # 签名整套有冻结旧件才可以恢复；旧布局保持只移除本次新件的原行为。
            try:
                require_idle()
                if frozen_signed:
                    # 先核对完整的已知边界再回退；第三份字节出现时不改写其他成员。
                    _verify_signed_footprint(directory, {**originals, **written})
                for relative in reversed(tuple(written)):
                    require_idle()
                    target = _cold_deploy_target(directory, relative) if frozen_signed else _target(directory, relative)
                    if not target.is_file() or _digest(target) != written[relative]:
                        raise EquipmentPluginDeploymentError('本次写入的组件已经变化，未覆盖现场文件。')
                    previous = originals[relative]
                    if relative in backups and previous is not None:
                        _replace_file(backups[relative], target, previous, require_idle,
                                      suffix='.rollback', expected_target=written[relative])
                    else:
                        require_idle()
                        target.unlink()
                    written.pop(relative)
                if frozen_signed:
                    require_idle()
                    _verify_signed_footprint(directory, originals)
            except Exception as rollback_error:
                # 撤权、游戏启动或现场变化时保留实际记录，不扩大清理副作用。
                preserve_backup = backup_root is not None
                detail = (
                    native_update_pending_detail()
                    if preserve_backup else '组件部署未完成；已保留本次实际写入记录，等待游戏退出后清理。'
                )
                raise NativeComponentFilesPendingCleanup(
                    detail,
                    deployment=result(),
                ) from rollback_error
            if frozen_signed:
                raise EquipmentPluginDeploymentError(localized_text(
                    None, 'integration.native_cleanup.rollback_restored',
                    '组件更新失败，已恢复更新前的文件。',
                )) from error
        if isinstance(error, (EquipmentPluginDeploymentError, PermissionError, NativeDirectoryBusy)):
            raise
        raise EquipmentPluginDeploymentError('原生组件部署失败，本次已写入的新组件已移除；未恢复旧组件，请重新部署。') from error
    finally:
        if backup_root is not None and not preserve_backup:
            try:
                if backup_root.resolve() != backup_root:
                    raise OSError('backup directory identity changed')  # ui-text: internal
                if marker is not None:
                    marker.unlink(missing_ok=True)
                for backup in backups.values():
                    if not backup.parent.is_symlink() and backup.parent.resolve().is_relative_to(backup_root):
                        backup.unlink(missing_ok=True)
                plugins = backup_root / 'plugins'
                if plugins.is_dir() and not plugins.is_symlink():
                    plugins.rmdir()
                backup_root.rmdir()
            except OSError:
                # 仅移除本次生成的固定成员；锁定或未知内容留现场不扩大副作用。
                pass
        leases.close()


def deploy_native_plugin(
    *, application_root: str | Path, game_executable_path: str | Path,
    operation_guard: Callable[[str], None] | None,
    game_running: Callable[[], bool | None] | None = None,
    expected_existing_files: Mapping[str, str | None] | None = None,
    cleanup_legacy_proxy: bool = False,
    deployment_record: Mapping[str, object] | None = None,
    prefer_packaged_upgrade: bool = False,
) -> NativePluginDeployment:
    require_operation(operation_guard, 'native_load')
    executable = game_executable(game_executable_path)
    bundle = inspect_native_plugin_bundle(application_root)
    try:
        shared_update = prepare_shared_proxy_update(
            Path(application_root).expanduser().resolve(), executable.parent, bundle,
            prefer_packaged_upgrade=prefer_packaged_upgrade,
        )
        if shared_update is not None and not shared_update.changes_files:
            return NativePluginDeployment(executable, executable.parent / NATIVE_PLUGIN_DEPLOYMENT_PATHS['host'],
                                          '', executable.parent, None, {}, deployment_layout=bundle.layout)
    except (OSError, ValueError) as error:
        if TOOLKIT_ROLE in bundle.roles and not toolkit_directory_clear(executable.parent):
            raise NativeComponentExistingSetUnverified(toolkit_directory_issue()) from error
        raise NativeComponentExistingSetUnverified(_unknown_component_detail("d3d12.dll / plugins" if TOOLKIT_ROLE in bundle.roles else SHARED_CATALOG_NAME)) from error

    def wrap(record: NativeComponentFilesDeployment) -> NativePluginDeployment:
        return NativePluginDeployment(
            executable, record.directory / NATIVE_PLUGIN_DEPLOYMENT_PATHS['host'],
            record.managed_files.get(NATIVE_PLUGIN_DEPLOYMENT_PATHS['host'], ''),
            record.directory, record.backup_path, dict(record.managed_files), deployment_layout=bundle.layout,
        )

    try:
        return wrap(deploy_native_component_files(
            application_root=application_root, directory_path=executable.parent,
            operation_guard=operation_guard,
            game_running=game_running,
            expected_existing_files=expected_existing_files,
            cleanup_legacy_proxy=cleanup_legacy_proxy,
            game_executable_file=executable, deployment_record=deployment_record, shared_update=shared_update,
        ))
    except NativeDirectoryBusy as error:
        raise EquipmentPluginDeploymentError(native_directory_busy_detail()) from error
    except NativeComponentFilesPendingCleanup as error:
        raise PluginDeploymentPendingCleanup(str(error), deployment=wrap(error.deployment)) from error


def cleanup_native_component_files(
    *, directory_path: str | Path, managed_files: dict[str, str],
    game_running: Callable[[], bool | None] | None = None,
) -> NativePluginCleanupResult:
    probe = game_running or game_process_running
    if probe():
        return NativePluginCleanupResult('waiting_game_exit', '游戏未关闭，暂时不能清理组件。请完全退出游戏后重新检测。')
    directory = Path(directory_path).expanduser()
    if not directory.is_absolute():
        raise EquipmentPluginDeploymentError('组件清理目录必须是已记录的绝对路径。')
    directory = directory.resolve()
    if has_pending_native_update(directory):
        return NativePluginCleanupResult('conflict', native_update_pending_detail(directory))
    files = dict(managed_files)
    try:
        # 升级后的字节可变；清理归属按正式固定文件名和路径，不依赖历史哈希。
        for relative in files:
            _target(directory, relative)
        # 先移除自动加载入口；清理不会恢复事务备份。
        ordered = sorted(files, key=lambda relative: relative != NATIVE_PLUGIN_DEPLOYMENT_PATHS['host'])
        for relative in ordered:
            if probe():
                return NativePluginCleanupResult('waiting_game_exit', '游戏在清理过程中启动，剩余组件尚未清理。请完全退出游戏后重新检测。')
            target = _target(directory, relative)
            if target.exists():
                target.unlink()
    except EquipmentPluginDeploymentError as error:
        return NativePluginCleanupResult('conflict', str(error))
    except OSError as error:
        raise EquipmentPluginDeploymentError('无法清理已记录组件，请保持游戏关闭并重试。') from error
    if probe():
        return NativePluginCleanupResult('waiting_game_exit', '组件文件已清理，游戏仍需退出以结束已加载会话。')
    return NativePluginCleanupResult('cleaned', '已按固定文件名清理本程序记录的原生组件。')


def cleanup_native_plugin(
    *, game_executable_path: str | Path, managed_files: dict[str, str],
    game_running: Callable[[], bool | None] | None = None,
) -> NativePluginCleanupResult:
    executable = Path(str(game_executable_path).strip().strip('"')).expanduser()
    if not executable.is_absolute() or executable.name.casefold() != GAME_EXECUTABLE_NAME.casefold():
        raise EquipmentPluginDeploymentError('清理记录中的游戏主程序路径无效。')
    directory = executable.parent.resolve()
    if not directory.exists():
        return NativePluginCleanupResult('cleaned', '没有待清理的游戏目录组件。')
    try:
        with native_directory_lease(directory):
            if has_pending_native_update(directory):
                return NativePluginCleanupResult('conflict', native_update_pending_detail(directory))
            # 旧的 Calc 记录不能授权后台删除 DPS 仍在管理的宿主或插件。
            if managed_files:
                try:
                    (directory / '.nte-proxy.json').lstat()
                except FileNotFoundError:
                    pass
                except OSError as error:
                    raise EquipmentPluginDeploymentError(_unknown_component_detail('.nte-proxy.json')) from error
                else:
                    return NativePluginCleanupResult('conflict', _unknown_component_detail('.nte-proxy.json'))
            if managed_files and set(managed_files) <= set(TOOLKIT_PATHS.values()) and (
                any(name.startswith("plugins/") for name in managed_files)
                or any((directory / name).exists() for name in TOOLKIT_PATHS.values() if name.startswith("plugins/"))
            ):
                # 后台仅处理登记的四件。先固定全部目标，不能删掉混合归属中的一部分。
                return _cleanup_manual_native_directory(directory, None, managed_files, game_running or game_process_running)
            return cleanup_native_component_files(
                directory_path=directory, managed_files=managed_files, game_running=game_running,
            )
    except NativeDirectoryBusy:
        return NativePluginCleanupResult('conflict', native_directory_busy_detail())
    except EquipmentPluginDeploymentError as error:
        return NativePluginCleanupResult('conflict', str(error))


def cleanup_manual_native_plugin(
    *, application_root: str | Path, game_executable_path: str | Path,
    managed_files: dict[str, str], game_running: Callable[[], bool | None] | None = None,
) -> NativePluginCleanupResult:
    """清理选中目录的固定组件；不递归删除目录。"""
    probe = game_running or game_process_running
    if probe() is not False:
        return NativePluginCleanupResult('waiting_game_exit', '游戏未关闭，暂时不能清理组件。请完全退出游戏后重新检测。')
    executable = Path(str(game_executable_path).strip().strip('"')).expanduser()
    if not executable.is_absolute() or executable.name.casefold() != GAME_EXECUTABLE_NAME.casefold():
        raise EquipmentPluginDeploymentError('清理记录中的游戏主程序路径无效。')
    directory = executable.parent.resolve()
    if not directory.exists():
        return _cleanup_manual_native_directory(directory, application_root, managed_files, probe)
    try:
        with native_directory_lease(directory):
            return _cleanup_manual_native_directory(directory, application_root, managed_files, probe)
    except NativeDirectoryBusy:
        return NativePluginCleanupResult('conflict', native_directory_busy_detail())


def _cleanup_manual_native_directory(
    directory: Path, application_root: str | Path | None, managed_files: dict[str, str],
    probe: Callable[[], bool | None],
) -> NativePluginCleanupResult:
    if has_pending_native_update(directory):
        return NativePluginCleanupResult('conflict', native_update_pending_detail(directory))
    observed: dict[str, str] = {}
    cleanup_paths = _GAME_CLEANUP_PATHS | {SHARED_CATALOG_NAME}

    def changed(relative: str) -> NativePluginCleanupResult:
        return NativePluginCleanupResult('conflict', localized_text(
            None, 'auto.integrations.components.native_files.cleanup_manual_native_plugin.f638da1a4',
            '{relative} 在核对后发生变化，已保留剩余组件。', relative=relative,
        ))

    try:
        for relative in managed_files:
            _manual_cleanup_target(directory, relative)
        bundle = inspect_native_plugin_bundle(application_root) if application_root is not None else None
        if bundle is None:
            cleanup_paths = set(TOOLKIT_PATHS.values())
        if bundle is None or TOOLKIT_ROLE in bundle.roles:
            try:
                (directory / ".nte-proxy.json").lstat()
            except FileNotFoundError:
                pass
            else:
                return changed(".nte-proxy.json")
            # 新模式不拥有遗留的市场声明，不能依据文件名删除外部文件。
            cleanup_paths = cleanup_paths - {SHARED_CATALOG_NAME}
        signed_history = any(relative.startswith('plugins/') for relative in managed_files)
        if (bundle is None or bundle.layout in HOT_PLUGIN_LAYOUTS or signed_history) and directory.is_dir():
            _require_signed_layout_paths(directory, cleanup_paths)
        for relative in sorted(cleanup_paths):
            target = _cold_deploy_target(directory, relative)
            if target.exists():
                observed[relative] = _digest(target)
        if bundle is None:
            for name, digest in observed.items():
                if digest != managed_files.get(name):
                    return changed(name)
        elif TOOLKIT_ROLE in bundle.roles:
            if not bundle.ready:
                return changed("d3d12.dll / plugins")
            known = {name: bundle.files[bundle.roles[role]] for role, name in bundle.deployment_paths.items()}
            if not any(observed == cohort for cohort in bundle.upgrade_from_sets):
                for name, digest in observed.items():
                    if (digest not in (known.get(name), managed_files.get(name))
                            and digest not in bundle.upgrade_from.get(name, ())):
                        return changed(name)
        if probe() is not False:
            return NativePluginCleanupResult('waiting_game_exit', '游戏未关闭，暂时不能清理组件。请完全退出游戏后重新检测。')
        # 清理整个固定部署时末尾移除它的清单，避免留下已无宿主的安装记录。
        ordered = sorted(observed, key=lambda relative: (
            relative == SHARED_CATALOG_NAME, relative != NATIVE_PLUGIN_DEPLOYMENT_PATHS['host'],
        ))
        with ExitStack() as pins:
            targets = []
            # 整套通过最终核对才可开始删除；后面的文件被占用时仍保住宿主和其他组件。
            # Windows 关闭句柄才提交删除，反向取得以便退栈时先移除宿主。
            for relative in reversed(ordered):
                target = _cold_deploy_target(directory, relative)
                pinned = pins.enter_context(pin_cleanup_target(target))
                if pinned is None:
                    return changed(relative)
                digest, remove = pinned
                if digest != observed[relative]:
                    return changed(relative)
                targets.append((relative, target, remove))
            for relative, _target_path, remove in reversed(targets):
                if probe() is not False:
                    return NativePluginCleanupResult('waiting_game_exit', '游戏在清理过程中启动，剩余组件尚未清理。请完全退出游戏后重新检测。')
                _cold_deploy_target(directory, relative)
                if not remove():
                    return changed(relative)
        for relative, target, _remove in targets:
            if target.exists():
                return changed(relative)
    except EquipmentPluginDeploymentError as error:
        return NativePluginCleanupResult('conflict', str(error))
    except OSError as error:
        raise EquipmentPluginDeploymentError('无法清理游戏目录原生组件，请保持游戏关闭并重试。') from error
    if probe() is not False:
        return NativePluginCleanupResult('waiting_game_exit', '组件文件已清理，游戏仍需退出以结束已加载会话。')
    return NativePluginCleanupResult('cleaned', '已按固定文件名清理游戏目录原生组件。')
