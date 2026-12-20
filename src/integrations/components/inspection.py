# 分别核对实际部署的代理文件与实际登记工作区，不把随附包当作运行事实。
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import stat
from types import MappingProxyType
from typing import Mapping

from src.domain.localization.catalog import TextCatalog, localized_text
from src.integrations.components._calc_private_manifest import CALC_PRIVATE_MANIFEST_NAME
from src.integrations.components._component_records import MIN_SHARED_VERSIONS
from src.integrations.components.native_plugin_bundle import (
    NATIVE_PLUGIN_DEPLOYMENT_PATHS, NATIVE_PLUGIN_LAYOUT, SPLIT_PLUGIN_LAYOUT, NativePluginBundleInspection,
    TOOLKIT_ROLE, TOOLKIT_PATHS, RETIRED_PATHS,
    SHARED_SIDECAR_ROLES, inspect_native_plugin_bundle, is_complete_signed_deployment_set,
)
from src.integrations.components.environment import EquipmentPluginDeploymentError, game_executable

_LOCALE_PREFIX = "integration.inspection."
_REPARSE_POINT = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
_SHARED_MEMBER_MAX_BYTES = 64 * 1024 * 1024  # 与 Toolkit 共用整包的单件上限一致。


def _plain(info: os.stat_result, *, directory: bool = False) -> bool:
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    return valid and not getattr(info, 'st_file_attributes', 0) & _REPARSE_POINT


def _case_conflicts(directory: Path, expected: set[str]) -> set[str]:
    names = {name.casefold(): name for name in expected}
    return {names[path.name.casefold()] for path in directory.iterdir()
            if path.name.casefold() in names and path.name != names[path.name.casefold()]}


def signed_layout_conflicts(directory: Path, paths: Collection[str]) -> set[str]:
    """路径名字也是签名边界；同名异形或不可读取时保护现场，不当空位。"""
    root_names = {name for name in paths if '/' not in name}
    plugins = {name.removeprefix('plugins/') for name in paths if name.startswith('plugins/')}
    try:
        unexpected = _case_conflicts(directory, root_names | {'plugins'})
    except OSError:
        return set(paths)
    result = unexpected & root_names
    parent = directory / 'plugins'
    if 'plugins' in unexpected:
        return result | {f'plugins/{name}' for name in plugins}
    try:
        if not _plain(parent.lstat(), directory=True):
            mismatched = plugins
        else:
            mismatched = _case_conflicts(parent, plugins)
    except FileNotFoundError:
        mismatched = set()
    except OSError:
        mismatched = plugins
    return result | {f'plugins/{name}' for name in mismatched}


@dataclass(frozen=True)
class _SignedDiskStamp:
    entries: tuple[tuple[int, ...] | None, ...]
    name_conflicts: frozenset[str]

    def members_present(self, paths: tuple[str, ...]) -> set[str]:
        # 前两项为根目录和 plugins 目录，之后才是按 paths 排列的文件。
        return {path for path, entry in zip(paths, self.entries[2:], strict=True) if entry is not None}


def _signed_disk_stamp(directory: Path, paths: tuple[str, ...]) -> _SignedDiskStamp | None:
    """用轻量元数据发现变化；只有完整哈希核对才能判定组件字节一致。"""
    def lstat_if_present(path: Path) -> os.stat_result | None:
        try:
            return path.lstat()
        except FileNotFoundError:
            return None

    def identity(info: os.stat_result | None, *, directory: bool = False) -> tuple[int, ...] | None:
        if info is None:
            return None
        base = (info.st_dev, info.st_ino, info.st_mode, getattr(info, 'st_file_attributes', 0))
        # 目录的无关文件变化不应触发重读整套；规范名称另行核对。
        return base if directory else (*base, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    try:
        root = directory.lstat()
        if not _plain(root, directory=True):
            return None
        plugins = lstat_if_present(directory / 'plugins')
        inspect_plugins = plugins is not None and _plain(plugins, directory=True)
        members = tuple(
            identity(lstat_if_present(directory / path))
            if inspect_plugins or not path.startswith('plugins/') else None for path in paths
        )
        return _SignedDiskStamp(
            (identity(root, directory=True), identity(plugins, directory=True), *members),
            frozenset(signed_layout_conflicts(directory, paths)),
        )
    except OSError:
        return None


def _read_signed_target(
    path: Path, expected_size: int | None, *, has_previous_identity: bool,
) -> tuple[str, int | None]:
    info = path.lstat()
    if not _plain(info):
        return '', None
    if info.st_size != expected_size and (not has_previous_identity or info.st_size > _SHARED_MEMBER_MAX_BYTES):
        return '', info.st_size
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not _plain(opened) or not os.path.samestat(info, opened):
            return '', None
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        last = os.fstat(stream.fileno())
        named = path.lstat()
        if not _plain(named) or not os.path.samestat(last, named):
            return '', None
        if (opened.st_size, opened.st_mtime_ns) != (last.st_size, last.st_mtime_ns):
            return '', None
    return digest, last.st_size


def _text(
    text_catalog: TextCatalog | None,
    suffix: str,
    fallback: str,
    **values: object,
) -> str:
    """本文件用户可见核对问题统一挂在本模块前缀下；目录缺该 key 时逐字回退中文基线。"""

    return localized_text(text_catalog, f"{_LOCALE_PREFIX}{suffix}", fallback, **values)


@dataclass(frozen=True)
class NativePluginFileInspection:
    relative_path: str
    present: bool
    sha256: str
    size_bytes: int | None
    expected_sha256: str
    expected_size_bytes: int | None
    matches_bundle: bool
    matches_record: bool
    matches_predecessor: bool = False


@dataclass(frozen=True)
class NativePluginDeploymentInspection:
    game_directory: Path | None
    files: Mapping[str, NativePluginFileInspection]
    bundle_ready: bool
    issues: tuple[str, ...]
    expected_paths: tuple[str, ...]
    layout: str = NATIVE_PLUGIN_LAYOUT
    matches_signed_predecessor_set: bool = False
    has_signed_predecessor_host: bool = False
    signature_layout_stamp: _SignedDiskStamp | None = None
    verified_shared_paths: frozenset[str] = frozenset()
    pending_signed_upgrade: bool = False
    shared_verified_against: NativePluginBundleInspection | None = field(default=None, repr=False, compare=False)
    verified_repair_available: bool = False
    missing_shared_catalog: bool = False
    read_interrupted: bool = False

    @property
    def observation_stable(self) -> bool:
        return self.layout != SPLIT_PLUGIN_LAYOUT or self.signature_layout_stamp is not None

    @property
    def _complete_layout(self) -> bool:
        return (self.observation_stable and self.bundle_ready and not self.missing_shared_catalog
                and bool(self.expected_paths) and self.files.keys() == set(self.expected_paths))

    @property
    def files_compatible(self) -> bool:
        return self._complete_layout and all(item.matches_bundle for item in self.files.values())

    @property
    def runtime_files_compatible(self) -> bool:
        # 复用不改变文件归属；共用件核对自身记录，专用件另验签。
        return self._complete_layout and all(
            item.matches_bundle or name in self.verified_shared_paths for name, item in self.files.items()
        )


def toolkit_directory_issue(text_catalog=None) -> str:
    return localized_text(
        text_catalog, "integration.inspection.issue.toolkit_retired",
        "检测到旧版专用组件或路径异常。请退出游戏，核对并清理已确认归属的旧套件，再部署四组件。未知文件请保留。",
    )


def toolkit_directory_clear(directory: Path) -> bool:
    """四件宿主不能与旧专用插件混装。旧件只识别，不因布局变化自动接管或删除。"""
    stamp = _signed_disk_stamp(directory, RETIRED_PATHS)
    return stamp is not None and not stamp.name_conflicts and not stamp.members_present(RETIRED_PATHS)


def _deployed_layout_stamp(directory: Path, paths: tuple[str, ...]) -> _SignedDiskStamp | None:
    from src.integrations.components.shared_catalog_discovery import SHARED_CATALOG_NAME

    # 旧检查缓存也要感知共用清单新增、删除或替换。
    if set(paths) == set(TOOLKIT_PATHS.values()):
        return _signed_disk_stamp(directory, paths) if toolkit_directory_clear(directory) else None
    return _signed_disk_stamp(directory, (*paths, SHARED_CATALOG_NAME))


def deployed_signed_snapshot_current(deployment: NativePluginDeploymentInspection | None) -> bool:
    """复用只读检查缓存前，确认上次冻结的签名布局未变。"""
    if deployment is None or getattr(deployment, 'layout', None) != SPLIT_PLUGIN_LAYOUT:
        return True
    stamp, directory = deployment.signature_layout_stamp, deployment.game_directory
    return stamp is not None and directory is not None and stamp == _deployed_layout_stamp(directory, deployment.expected_paths)


def _recorded_files_for_game(
    deployment: Mapping[str, object], executable: Path,
) -> Mapping[str, str]:
    """旧记录的哈希只用于其绑定的安装，不跨目录认领同字节文件。"""
    raw_path = deployment.get("game_executable")
    files = deployment.get("managed_files")
    if not isinstance(raw_path, str) or not isinstance(files, Mapping) or not files:
        return {}
    try:
        recorded = Path(raw_path.strip().strip('"')).expanduser()
        # Windows 可开启目录大小写敏感；比较规范路径字符串，不做额外折叠。
        if recorded.is_absolute() and str(recorded.resolve()) == str(executable):
            return files
    except (OSError, RuntimeError, ValueError):
        pass
    return {}


def automatic_deployment_files_ok(
    deployment: NativePluginDeploymentInspection, *, layout: str,
) -> bool:
    """按同一来源判断可补齐或替换，用于后台部署与签名整套的手动部署。"""
    if layout == SPLIT_PLUGIN_LAYOUT and not deployment.observation_stable:
        return False
    present = tuple(item for item in deployment.files.values() if item.present)
    # 旧单宿主迁移仍按原规则；有签名布局组件就不把单件前驱拼成一套。
    if layout == SPLIT_PLUGIN_LAYOUT and (
        deployment.has_signed_predecessor_host or any(item.relative_path.startswith("plugins/") for item in present)
    ):
        return deployment.matches_signed_predecessor_set or all(item.matches_bundle for item in present)
    return all(item.matches_bundle or item.matches_record or item.matches_predecessor for item in present)


def matches_native_predecessor_projection(
    directory: Path, observed: Mapping[str, str], targets: Collection[str], known: Mapping[str, str],
) -> bool:
    """新布局不再写入旧旁签；覆盖前仍逐字节核对旧整套中被移出的文件。"""
    removed = tuple(sorted(known.keys() - set(targets)))
    if not removed or observed != {path: digest for path, digest in known.items() if path in targets}:
        return False
    paths = tuple(sorted(known))
    before = _signed_disk_stamp(directory, paths)
    if before is None or before.name_conflicts:
        return False
    try:
        return all(_read_signed_target(directory / name, None, has_previous_identity=True)[0] == known[name]
                   for name in removed) and before == _signed_disk_stamp(directory, paths)
    except OSError:
        return False


def inspect_deployed_native_plugin(
    *, application_root: str | Path, game_executable_path: str | Path,
    deployment_record: Mapping[str, object] | None = None,
    bundle_inspection: NativePluginBundleInspection | None = None,
    text_catalog: TextCatalog | None = None,
) -> NativePluginDeploymentInspection:
    """只核对实际组件文件，不探测登记、管道或业务就绪。"""
    bundle = bundle_inspection if bundle_inspection is not None else inspect_native_plugin_bundle(application_root)
    issues = list(bundle.issues)
    files = {}
    records: Mapping[str, str] = {}
    try:
        executable = game_executable(game_executable_path)
        game_directory = executable.parent
        if deployment_record:
            records = _recorded_files_for_game(deployment_record, executable)
    except EquipmentPluginDeploymentError:
        game_directory = None
        issues.append(_text(
            text_catalog, "issue.game_directory_unknown", "无法核对游戏主程序位置；尚未检查原生部署文件。"))
    strict_names = bundle.layout == SPLIT_PLUGIN_LAYOUT
    deployment_paths = bundle.deployment_paths
    original_paths = paths = tuple(deployment_paths.values())
    candidate_paths = {name for cohort in bundle.upgrade_from_sets for name in cohort} if strict_names else set()
    stamp = _deployed_layout_stamp(game_directory, paths) if game_directory is not None and strict_names else None
    if (TOOLKIT_ROLE in bundle.roles and game_directory is not None and stamp is None
            and not toolkit_directory_clear(game_directory)):
        issues.append(toolkit_directory_issue(text_catalog))
    shared_members: Mapping[str, tuple[int, str]] = {}
    rejected_manifest = read_interrupted = False
    pending_signed_upgrade = False
    verified_repair = missing_catalog = False
    pending_dlls = frozenset()
    if stamp is not None and game_directory is not None and bundle.ready:
        from src.integrations.components.shared_catalog_discovery import (
            SHARED_CATALOG_NAME, inspect_calc_shared_directory, prepare_shared_proxy_update,
        )

        toolkit = TOOLKIT_ROLE in bundle.roles
        installed = stamp.members_present(paths if toolkit else (*paths, SHARED_CATALOG_NAME))
        missing_catalog = (not toolkit and bundle.individual_private_proofs) and SHARED_CATALOG_NAME not in installed
        private_only = (missing_catalog and CALC_PRIVATE_MANIFEST_NAME in installed
                        and installed.isdisjoint(MIN_SHARED_VERSIONS))
        if toolkit or SHARED_CATALOG_NAME in installed | stamp.name_conflicts or private_only:
            before = stamp
            # 仅余专用清单时也核对其签名，不能因为共用件已清理就退回旧整包哈希。
            if SHARED_SIDECAR_ROLES.intersection(deployment_paths):
                deployment_paths = {role: path for role, path in deployment_paths.items()
                                    if role not in SHARED_SIDECAR_ROLES}
                paths = tuple(deployment_paths.values())
                stamp = _deployed_layout_stamp(game_directory, paths)
            try:
                if not toolkit and CALC_PRIVATE_MANIFEST_NAME not in paths:
                    shared_members = inspect_calc_shared_directory(game_directory, bundle).members
                else:
                    plan = prepare_shared_proxy_update(Path(application_root).resolve(), game_directory, bundle)
                    if plan is None or plan.previous_files is None:
                        raise ValueError('catalog changed during inspection')
                    shared_members = plan.verified
                    pending_dlls = plan.pending_dlls
                    pending_signed_upgrade = plan.waits_for_version_confirmation
                    verified_repair = plan.changes_files
                    if plan.changes_files and not pending_dlls and SHARED_CATALOG_NAME in plan.previous_files:
                        raise ValueError('signed manifest requires replacement')
            except (OSError, ValueError) as error:
                read_interrupted = isinstance(error, OSError) and not isinstance(error, FileNotFoundError)
                rejected_manifest = True
                issues.append(_text(
                    text_catalog, "issue.mismatched_file",
                    "实际原生组件尚未与配套整包核对匹配：{relative}", relative="d3d12.dll / plugins" if toolkit else SHARED_CATALOG_NAME,
                ))
            if before != _deployed_layout_stamp(game_directory, original_paths):
                read_interrupted |= not rejected_manifest
                stamp = None
    conflicts = stamp.name_conflicts if stamp is not None else set(paths)
    for role, relative in deployment_paths.items():
        source = bundle.roles.get(role, "")
        expected = bundle.files.get(source, "")
        expected_size = bundle.file_sizes.get(source)
        recorded = records.get(relative, "")
        predecessors = bundle.upgrade_from.get(relative, ())
        actual, size, present = "", None, False
        if game_directory is not None:
            target = game_directory / relative
            try:
                if strict_names:
                    # 文件访问异常应保留为未核验目标，不授予自动覆盖权限。
                    present = True
                    if relative not in conflicts:
                        if relative in shared_members:
                            # 复用本次清单核对结果，不再重复读取同一个文件。
                            size, actual = shared_members[relative]
                        else:
                            actual, size = _read_signed_target(
                                target, expected_size,
                                has_previous_identity=bool(relative in candidate_paths or predecessors
                                                           or (isinstance(recorded, str) and recorded)),
                            )
                else:
                    present = target.is_file() and not target.is_symlink()
                if present and not strict_names:
                    with target.open("rb") as stream:
                        actual = hashlib.file_digest(stream, "sha256").hexdigest()
                    size = target.stat().st_size
            except FileNotFoundError:
                if strict_names:
                    present = False
            except OSError:
                read_interrupted = True
                issues.append(_text(
                    text_catalog, "issue.unreadable_file", "无法读取实际原生组件：{relative}", relative=relative))
            # 无共用清单时仍核对旧整套前驱，但新交付不要求补装旧旁签。
            ignored_missing = missing_catalog and relative.endswith('.dll.sig')
            if (pending_dlls or missing_catalog) and relative == CALC_PRIVATE_MANIFEST_NAME:
                ignored_missing = True
            if not present and not ignored_missing:
                issues.append(_text(
                    text_catalog, "issue.missing_file", "游戏目录缺少原生组件：{relative}", relative=relative))
        # 整包、磁盘字节、登记与前驱分别是事实；文件匹配不授予业务能力。
        matches = bundle.ready and present and bool(actual) and actual == expected and size == expected_size
        if relative in pending_dlls:
            matches = False
        if (present and not matches and relative not in shared_members
                and not (pending_dlls and relative == CALC_PRIVATE_MANIFEST_NAME)):
            issues.append(_text(
                text_catalog, "issue.mismatched_file",
                "实际原生组件尚未与配套整包核对匹配：{relative}", relative=relative,
            ))
        files[relative] = NativePluginFileInspection(
            relative, present, actual, size, expected, expected_size, bool(matches),
            bool(actual) and isinstance(recorded, str) and actual == recorded.strip().casefold(),
            bundle.ready and present and bool(actual) and actual in predecessors,
        )
    if missing_catalog and not issues:
        for name in ((SHARED_CATALOG_NAME,) if toolkit else (SHARED_CATALOG_NAME, CALC_PRIVATE_MANIFEST_NAME)):
            if name not in installed:
                issues.append(_text(
                    text_catalog, "issue.missing_file", "游戏目录缺少原生组件：{relative}", relative=name))
    matches_cohort = signed_predecessor_host = False
    if bundle.ready and strict_names:
        observed = {name: item.sha256 for name, item in files.items() if item.present}
        observed_matches_record = all(item.matches_record for item in files.values() if item.present)
        # 旧版本合并记录可能仍含前代单 DLL，不把它当成签名布局的成员。
        record_set = set(records) - {NATIVE_PLUGIN_DEPLOYMENT_PATHS["capture_plugin"]}
        record_is_cohort = is_complete_signed_deployment_set(record_set)
        host = files[bundle.deployment_paths["host"]]
        signed_predecessor_host = (record_is_cohort and host.matches_record) or any(
            host.sha256 == cohort[host.relative_path] for cohort in bundle.upgrade_from_sets
        )
        matches_cohort = (record_is_cohort and observed_matches_record and observed.keys() == record_set) or any(
            observed == cohort for cohort in bundle.upgrade_from_sets
        )
        if not matches_cohort and game_directory is not None and CALC_PRIVATE_MANIFEST_NAME in paths:
            reviewed = tuple(bundle.upgrade_from_sets)
            if record_is_cohort and observed_matches_record:
                reviewed += ({name: records[name] for name in record_set},)
            matches_cohort = any(matches_native_predecessor_projection(game_directory, observed, paths, old)
                                 for old in reviewed)
    # 另一客户端可能在本次哈希核对期间已完成替换，未决记录不会一直存在。
    if rejected_manifest or (
        stamp is not None and game_directory is not None and stamp != _deployed_layout_stamp(game_directory, paths)
    ):
        read_interrupted |= not rejected_manifest
        stamp = None
    return NativePluginDeploymentInspection(
        game_directory, MappingProxyType(files), bundle.ready, tuple(issues),
        expected_paths=paths, layout=bundle.layout, matches_signed_predecessor_set=matches_cohort,
        has_signed_predecessor_host=signed_predecessor_host, signature_layout_stamp=stamp,
        verified_shared_paths=frozenset(shared_members) if stamp is not None else frozenset(),
        pending_signed_upgrade=pending_signed_upgrade and stamp is not None,
        verified_repair_available=verified_repair and stamp is not None and not stamp.name_conflicts,
        missing_shared_catalog=missing_catalog, read_interrupted=read_interrupted,
        shared_verified_against=bundle if stamp is not None and MIN_SHARED_VERSIONS.keys() <= shared_members.keys() else None,
    )
