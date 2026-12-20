# 只读核对旧组件证据并生成升级引导状态，不修改游戏或账号数据。
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from src.domain.localization.catalog import localized_text
from src.integrations.components.legacy_game_proxy import legacy_game_proxy_present
from src.integrations.components.native_plugin_bundle import (
    NATIVE_PLUGIN_LAYOUTS, TOOLKIT_PATHS, TOOLKIT_ROLE, inspect_native_plugin_bundle,
)
from src.integrations.components.shared_catalog_discovery import (
    observe_runtime_shared_catalog, prepare_shared_proxy_update, shared_version_upgrade_pending,
)
from src.integrations.components.inspection import inspect_deployed_native_plugin
from src.integrations.components.environment import (
    EquipmentPluginDeploymentError, mod_workspace_registry_snapshot, moved_hd_game_executable,
)


@dataclass(frozen=True)
class UpgradeEvidence:
    kind: str
    reason: str
    detail: str
    method: str

    @property
    def requires_attention(self) -> bool:
        return self.kind in {"legacy", "update", "path_unknown", "signed_version_update", "relocated", "dps_managed"}


def loader_upgrade_pending(application_root: Path, workspace: Path) -> bool:
    """手动启动前重新核对实际工作区，不用上次引导结果授权替换。"""
    bundle = inspect_native_plugin_bundle(application_root)
    return TOOLKIT_ROLE in bundle.roles and shared_version_upgrade_pending(application_root, workspace, bundle)


def _game_toolkit_matches(root, directory, bundle) -> bool:
    # 只复用现有只读部署计划，不把“可补缺件”或“旧件可升级”当成已匹配。
    if TOOLKIT_ROLE not in bundle.roles:
        return False
    try:
        plan = prepare_shared_proxy_update(root, directory, bundle)
    except (ValueError, OSError):
        return False
    return plan is not None and not plan.changes_files


def _has_game_native_files(directory: Path) -> bool:
    return any((directory / name).is_file() for name in ("NTE_Capture.dll", *TOOLKIT_PATHS.values()))


def _game_directory_compatible(*, application_root: Path, path: Path, deployment: Mapping, bundle, moved: bool) -> bool:
    inspection = inspect_deployed_native_plugin(
        application_root=application_root, game_executable_path=path,
        deployment_record={} if moved else deployment, bundle_inspection=bundle,
    )
    compatible = inspection.files_compatible
    if not compatible and bundle.ready:
        # 已签共用套按能力复用；缺 Calc 专用件由既有部署入口处理，不进入旧套清理。
        shared = observe_runtime_shared_catalog(inspection, bundle)
        compatible = (shared is not None and shared.reusable
                      and not getattr(inspection, "pending_signed_upgrade", False))
    return compatible


def _game_directory_conflict_evidence(
    *, application_root: Path, game_directory: Path, bundle, method: str, text_catalog=None,
) -> UpgradeEvidence:
    # 游戏目录存在 DPS 回执且现场组件不在 upgrade_from 内时，不导向清理死循环。
    if not shared_version_upgrade_pending(application_root, game_directory, bundle):
        try:
            (game_directory / ".nte-proxy.json").lstat()
        except FileNotFoundError:
            pass
        except OSError as error:
            return UpgradeEvidence(
                "path_unknown",
                localized_text(text_catalog, "components.upgrade_guide.reason.read_legacy_state_failed",
                               "读取旧组件状态失败。"),
                type(error).__name__, method)
        else:
            return UpgradeEvidence(
                "dps_managed",
                localized_text(
                    text_catalog, "components.upgrade_guide.reason.dps_managed_mismatch",
                    "游戏目录存在 DPS 回执，且存在未登记版本的组件。",
                ),
                localized_text(
                    text_catalog, "components.upgrade_guide.detail.dps_managed_update",
                    "Calc 不会清理或覆盖 DPS 回执下的未知版本文件。请退出游戏并在 DPS 中更新或卸载，或前往环境设置改用 Loader 方式。",
                ),
                method)
    return UpgradeEvidence(
        "update",
        localized_text(text_catalog, "components.upgrade_guide.reason.component_mismatch",
                       "当前组件与本版本配套文件不一致。"),
        localized_text(text_catalog, "components.upgrade_guide.detail.redeploy",
                       "先关闭游戏和启动器，清理旧组件，再部署当前版本。"),
        method)


def inspect_upgrade_evidence(*, application_root: Path, game_path: str,
                             deployment: Mapping, loader=None,
                             text_catalog=None) -> UpgradeEvidence:
    """仅读配置或记录中的游戏与工作区；文件匹配不提升为连接和业务就绪。"""
    method = "loader" if deployment.get("loading_method") == "loader" else "native-capture"
    recorded_path = str(deployment.get("game_executable") or "")
    raw_path = (recorded_path or game_path).strip().strip('"')
    path = Path(raw_path).expanduser() if raw_path else None
    has_record = any(deployment.get(key) for key in (
        "deployed_sha256", "managed_files", "workspace_path", "native_workspace_root",
    ))
    if path is None or not path.is_absolute() or path.name.casefold() != "htgame.exe":
        if has_record:
            return UpgradeEvidence(
                "path_unknown",
                localized_text(text_catalog, "components.upgrade_guide.reason.path_unknown_recorded",
                               "旧部署记录中的游戏位置尚未确认。"),
                localized_text(text_catalog, "components.upgrade_guide.detail.choose_game_path",
                               "请在环境设置中重新选择游戏主程序；不会改用搜索到的其他目录清理。"),
                method)
        return UpgradeEvidence(
            "none",
            localized_text(text_catalog, "components.upgrade_guide.reason.no_legacy_evidence",
                           "尚无旧插件部署证据。"),
            "", method)
    game_directory = path.parent
    try:
        proxy_present = legacy_game_proxy_present(game_directory)
    except OSError as error:
        return UpgradeEvidence(
            "path_unknown",
            localized_text(text_catalog, "components.upgrade_guide.reason.read_legacy_state_failed",
                           "读取旧组件状态失败。"),
            type(error).__name__, method)
    old_workspace = str(deployment.get("workspace_path") or "")
    old_record = has_record and deployment.get("deployment_layout") not in NATIVE_PLUGIN_LAYOUTS
    if proxy_present or old_record:
        try:
            registered, registry_path = mod_workspace_registry_snapshot()
        except (OSError, EquipmentPluginDeploymentError) as error:
            return UpgradeEvidence(
                "path_unknown",
                localized_text(text_catalog, "components.upgrade_guide.reason.read_workspace_registry_failed",
                               "读取旧工作区登记失败。"),
                type(error).__name__, method)
        reasons = []
        if proxy_present:
            reasons.append(localized_text(
                text_catalog, "components.upgrade_guide.reason.legacy_proxy_present",
                "游戏目录存在旧加载文件 dwmapi.dll"))
        if old_record:
            reasons.append(localized_text(
                text_catalog, "components.upgrade_guide.reason.old_deployment_record",
                "保留着旧版部署记录"))
        if old_workspace and registered and registry_path:
            try:
                if Path(old_workspace).expanduser().resolve() != Path(registry_path).expanduser().resolve():
                    reasons.append(localized_text(
                        text_catalog, "components.upgrade_guide.reason.mod_workspace_mismatch",
                        "Mod 工作区登记与旧记录不同"))
            except OSError:
                reasons.append(localized_text(
                    text_catalog, "components.upgrade_guide.reason.mod_workspace_recheck",
                    "Mod 工作区登记需要重新核对"))
        return UpgradeEvidence(
            "legacy", "；".join(reasons) + "。",
            localized_text(text_catalog, "components.upgrade_guide.detail.cleanup_legacy",
                           "旧组件需要先清理，再按当前加载方式部署。"), method)
    # 旧代理与旧工作区仍按原记录处理。迁移只改变本次只读核对位置，不转移文件归属。
    moved = moved_hd_game_executable(path, game_path)
    if moved is not None:
        path = moved
        game_directory = moved.parent
    if not path.is_file():
        if has_record:
            return UpgradeEvidence(
                "path_unknown",
                localized_text(text_catalog, "components.upgrade_guide.reason.game_executable_moved",
                               "原游戏主程序已不在记录位置。"),
                localized_text(text_catalog, "components.upgrade_guide.detail.confirm_game_path",
                               "请先在环境设置中确认游戏位置；旧记录仍按原目录处理。"),
                method)
        return UpgradeEvidence(
            "none",
            localized_text(text_catalog, "components.upgrade_guide.reason.no_legacy_evidence",
                           "尚无旧插件部署证据。"),
            "", method)
    signed_directory = game_directory
    if method == "loader":
        if not deployment.get("native_workspace_root"):
            if _has_game_native_files(game_directory):
                bundle = inspect_native_plugin_bundle(application_root)
                if not _game_directory_compatible(
                    application_root=application_root, path=path,
                    deployment=deployment, bundle=bundle, moved=moved,
                ):
                    return _game_directory_conflict_evidence(
                        application_root=application_root, game_directory=game_directory,
                        bundle=bundle, method=method, text_catalog=text_catalog,
                    )
            return UpgradeEvidence(
                "none",
                localized_text(text_catalog, "components.upgrade_guide.reason.no_loader_evidence",
                               "尚无 Loader 部署证据。"),
                "", method)
        try:
            workspace = loader.inspect_native_workspace()
            compatible = workspace.files_compatible
            signed_directory = getattr(workspace, "workspace_path", None)
        except (OSError, ValueError, AttributeError, EquipmentPluginDeploymentError) as error:
            return UpgradeEvidence(
                "path_unknown",
                localized_text(text_catalog, "components.upgrade_guide.reason.loader_workspace_check_failed",
                               "Loader 工作区核对失败。"),
                type(error).__name__, method)
        # Loader 工作区本身匹配时，仍须检查游戏目录是否残留旧版或冲突组件，避免游戏优先载入旧 DLL。
        if compatible and _has_game_native_files(game_directory):
            bundle = inspect_native_plugin_bundle(application_root)
            if not _game_directory_compatible(
                application_root=application_root, path=path,
                deployment=deployment, bundle=bundle, moved=moved,
            ):
                return _game_directory_conflict_evidence(
                    application_root=application_root, game_directory=game_directory,
                    bundle=bundle, method=method, text_catalog=text_catalog,
                )
    else:
        if not (has_record or _has_game_native_files(game_directory)):
            return UpgradeEvidence(
                "none",
                localized_text(text_catalog, "components.upgrade_guide.reason.no_legacy_evidence",
                               "尚无旧插件部署证据。"),
                "", method)
        bundle = inspect_native_plugin_bundle(application_root)
        compatible = _game_directory_compatible(
            application_root=application_root, path=path,
            deployment=deployment, bundle=bundle, moved=moved,
        )
    if not compatible:
        if method == "loader":
            bundle = inspect_native_plugin_bundle(application_root)
        if signed_directory is not None and shared_version_upgrade_pending(
            application_root, signed_directory, bundle,
        ):
            # 不伪造 Loader 就绪；已开始的清理/升级流程仍由控制器继续。
            defer = method == "loader" and _game_toolkit_matches(application_root, game_directory, bundle)
            return UpgradeEvidence(
                "deferred_loader_update" if defer else "signed_version_update",
                localized_text(text_catalog, "components.upgrade_guide.reason.component_mismatch",
                               "当前组件与本版本配套文件不一致。"),
                localized_text(text_catalog, "components.upgrade_guide.detail.deploy_signed_update",
                               "退出游戏后，从环境设置部署更新；无需先清理已验签的旧组件。"),
                method)
        if method == "native-capture":
            # 存在 DPS 回执且现场组件不在 upgrade_from 内时，Calc 既不清理也不覆盖，避免导向清理死循环。
            try:
                (game_directory / ".nte-proxy.json").lstat()
            except FileNotFoundError:
                pass
            except OSError as error:
                return UpgradeEvidence(
                    "path_unknown",
                    localized_text(text_catalog, "components.upgrade_guide.reason.read_legacy_state_failed",
                                   "读取旧组件状态失败。"),
                    type(error).__name__, method)
            else:
                return UpgradeEvidence(
                    "dps_managed",
                    localized_text(
                        text_catalog, "components.upgrade_guide.reason.dps_managed_mismatch",
                        "游戏目录存在 DPS 回执，且存在未登记版本的组件。",
                    ),
                    localized_text(
                        text_catalog, "components.upgrade_guide.detail.dps_managed_update",
                        "Calc 不会清理或覆盖 DPS 回执下的未知版本文件。请退出游戏并在 DPS 中更新或卸载，或前往环境设置改用 Loader 方式。",
                    ),
                    method)
            if moved:
                return UpgradeEvidence(
                    "relocated",
                    localized_text(text_catalog, "components.upgrade_guide.stage.deploy.reason",
                                   "工作模式已就绪，还差最后一步部署。"),
                    localized_text(text_catalog, "components.upgrade_guide.stage.deploy.next_step_d3d",
                                   "退出游戏后前往环境设置，按 D3D 方式部署。"),
                    method)
        return UpgradeEvidence(
            "update",
            localized_text(text_catalog, "components.upgrade_guide.reason.component_mismatch",
                           "当前组件与本版本配套文件不一致。"),
            localized_text(text_catalog, "components.upgrade_guide.detail.redeploy",
                           "先关闭游戏和启动器，清理旧组件，再部署当前版本。"),
            method)
    return UpgradeEvidence(
        "ready",
        localized_text(text_catalog, "components.upgrade_guide.reason.component_matched",
                       "组件文件已与当前版本匹配。"),
        localized_text(text_catalog, "components.upgrade_guide.detail.files_not_ready",
                       "文件核对不等于游戏内连接和同步就绪。"),
        method)
