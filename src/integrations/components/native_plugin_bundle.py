# 只读核对无界面采集 DLL、最小 D3D 入口与配套 Core 的发行声明。
from __future__ import annotations

from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from src.integrations.components.game_component_bundle import (
    GameComponentBundleInspection, _COMMIT, _HASH, _file_path, _unique_object,
)
from src.integrations.components._calc_private_manifest import (
    CALC_PRIVATE_MANIFEST_NAME, CALC_PRIVATE_MANIFEST_ROLE,
    private_manifest_details, authenticated_host_supports_private_manifest, read_calc_private_manifest,
)
from src.domain.localization.catalog import TextCatalog, localized_text


NATIVE_PLUGIN_LAYOUT = "native-capture-v1"
HOT_PLUGIN_LAYOUT = "native-plugins-v2"
SPLIT_PLUGIN_LAYOUT = "native-plugins-v3"
HOT_PLUGIN_LAYOUTS = frozenset({HOT_PLUGIN_LAYOUT, SPLIT_PLUGIN_LAYOUT})
NATIVE_PLUGIN_LAYOUTS = frozenset({NATIVE_PLUGIN_LAYOUT, *HOT_PLUGIN_LAYOUTS})
NATIVE_PLUGIN_CAPABILITIES = frozenset({
    "combat.hit_buff.v1", "character.snapshot.v1", "inventory.snapshot.v1",
    "team.snapshot.v1", "environment.snapshot.v1",
})
NATIVE_PLUGIN_DEPLOYMENT_PATHS = MappingProxyType({
    "host": "d3d12.dll", "capture_plugin": "NTE_Capture.dll",
})
HOT_PLUGIN_DEPLOYMENT_PATHS = MappingProxyType({
    "user_plugin": "plugins/NTE_PluginUser.dll",
    "user_signature": "plugins/NTE_PluginUser.dll.sig",
    "capture_plugin": "plugins/NTE_PluginCombat.dll",
    "capture_signature": "plugins/NTE_PluginCombat.dll.sig",
    "host": "d3d12.dll",
})


PERFORMANCE_DEPLOYMENT_PATHS = {
    'performance_plugin': 'plugins/NTE_PluginPerformance.dll',
    'performance_signature': 'plugins/NTE_PluginPerformance.dll.sig',
}
HUD_DEPLOYMENT_PATHS = {
    "hud_plugin": "plugins/NTE_PluginHUD.dll",
    "hud_signature": "plugins/NTE_PluginHUD.dll.sig",
}


TRAINING_DEPLOYMENT_PATHS = {
    "training_plugin": "plugins/NTE_PluginTraining.dll",
    "training_signature": "plugins/NTE_PluginTraining.dll.sig",
}

SHARED_MANIFEST_ROLE = "shared_manifest"
# 显式绑定四件交付；缺专用件不能把损坏的六件包解释成新包。
TOOLKIT_ROLE = "toolkit_profile"
TOOLKIT_POLICY = "toolkit-sha256-v1"
TOOLKIT_PATHS = {
    "host": "d3d12.dll", "capture_plugin": "plugins/NTE_PluginCombat.dll",
    "user_plugin": "plugins/NTE_PluginUser.dll", "training_plugin": "plugins/NTE_PluginTraining.dll",
}
RETIRED_PATHS = (
    *HUD_DEPLOYMENT_PATHS.values(), *PERFORMANCE_DEPLOYMENT_PATHS.values(), CALC_PRIVATE_MANIFEST_NAME,
    *(name + ".sig" for name in TOOLKIT_PATHS.values() if name.startswith("plugins/")),
)
SHARED_SIDECAR_ROLES = frozenset({"user_signature", "capture_signature", "training_signature"})


def native_deployment_paths(layout: str, roles=()) -> Mapping[str, str]:
    if layout == SPLIT_PLUGIN_LAYOUT:
        if TOOLKIT_ROLE in roles:
            return MappingProxyType(TOOLKIT_PATHS)
        paths = {**HOT_PLUGIN_DEPLOYMENT_PATHS, **HUD_DEPLOYMENT_PATHS, **PERFORMANCE_DEPLOYMENT_PATHS,
                 **(TRAINING_DEPLOYMENT_PATHS if set(roles) & TRAINING_DEPLOYMENT_PATHS.keys() else {})}
        if SHARED_MANIFEST_ROLE in roles:
            # 分件清单由部署计划单独写入，不能把它再当作一个插件重复复制。
            for role in SHARED_SIDECAR_ROLES:
                paths.pop(role, None)
        if CALC_PRIVATE_MANIFEST_ROLE in roles:
            del paths['hud_signature'], paths['performance_signature']
            paths[CALC_PRIVATE_MANIFEST_ROLE] = CALC_PRIVATE_MANIFEST_NAME
        return MappingProxyType(paths)
    if layout == HOT_PLUGIN_LAYOUT:
        return MappingProxyType({**HOT_PLUGIN_DEPLOYMENT_PATHS, **(PERFORMANCE_DEPLOYMENT_PATHS
                                if set(roles) & PERFORMANCE_DEPLOYMENT_PATHS.keys() else {})})
    if layout == NATIVE_PLUGIN_LAYOUT:
        return NATIVE_PLUGIN_DEPLOYMENT_PATHS
    raise ValueError("unsupported native layout")


def is_complete_signed_deployment_set(paths: Collection[str]) -> bool:
    names = set(paths)
    return any(names == set(native_deployment_paths(layout, optional).values())
               for layout, options in (
                   (HOT_PLUGIN_LAYOUT, ((), PERFORMANCE_DEPLOYMENT_PATHS)),
                   (SPLIT_PLUGIN_LAYOUT, ((), TRAINING_DEPLOYMENT_PATHS,
                                          (CALC_PRIVATE_MANIFEST_ROLE,),
                                          (*TRAINING_DEPLOYMENT_PATHS, CALC_PRIVATE_MANIFEST_ROLE))),
               ) for optional in options)


REQUIRED_NATIVE_PLUGIN_ROLES = frozenset({
    *NATIVE_PLUGIN_DEPLOYMENT_PATHS, "core", "capture_license", "capture_source", "core_license", "core_source",
})


@dataclass(frozen=True)
class NativePluginBundleInspection(GameComponentBundleInspection):
    layout: str = NATIVE_PLUGIN_LAYOUT
    file_sizes: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    input_digests: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    source_commits: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    capture_protocol_version: int | None = None
    native_capabilities: frozenset[str] = frozenset()
    upgrade_from: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: MappingProxyType({}))
    upgrade_from_sets: tuple[Mapping[str, str], ...] = ()
    individual_private_proofs: bool = False
    loader_issues: tuple[str, ...] = ()
    loader_checked: bool = False

    @property
    def deployment_paths(self) -> Mapping[str, str]:
        return native_deployment_paths(self.layout, self.roles)

    @property
    def loader_ready(self) -> bool:
        """Mod Loader 可选文件与基础整包均可用时才允许走 Loader 路径。"""
        return self.ready and not self.loader_issues


def native_upgrade_predecessors(payload: dict) -> Mapping[str, tuple[str, ...]]:
    """Validate reviewed predecessor hashes against exact game deployment paths."""
    declared = payload.get("upgrade_from", {})
    if not isinstance(declared, dict):
        raise ValueError("upgrade_from mapping")
    predecessors = {}
    for relative, hashes in declared.items():
        if relative not in {*NATIVE_PLUGIN_DEPLOYMENT_PATHS.values(), *HOT_PLUGIN_DEPLOYMENT_PATHS.values(),
                            *PERFORMANCE_DEPLOYMENT_PATHS.values(), *HUD_DEPLOYMENT_PATHS.values(),
                            *TRAINING_DEPLOYMENT_PATHS.values(), CALC_PRIVATE_MANIFEST_NAME}:
            raise ValueError("upgrade_from deployment path")
        if not isinstance(hashes, list) or not hashes or any(
            not isinstance(digest, str) or not _HASH.fullmatch(digest) for digest in hashes
        ):
            raise ValueError("upgrade_from SHA256 list")
        normalized = tuple(digest.casefold() for digest in hashes)
        if len(set(normalized)) != len(normalized):
            raise ValueError("upgrade_from duplicate SHA256")
        predecessors[relative] = normalized
    return MappingProxyType(predecessors)


def native_upgrade_predecessor_sets(payload: dict) -> tuple[Mapping[str, str], ...]:
    """签名布局的前驱逐整套声明，不从单文件列表合成版本。"""
    declared = payload.get("upgrade_from_sets", [])
    if not isinstance(declared, list) or len(declared) > 32:
        raise ValueError("upgrade_from_sets list")
    if not declared:
        return ()
    if payload.get("layout") != SPLIT_PLUGIN_LAYOUT:
        raise ValueError("upgrade_from_sets layout")
    targets = set(native_deployment_paths(SPLIT_PLUGIN_LAYOUT, payload.get("roles", {})).values())
    if CALC_PRIVATE_MANIFEST_ROLE in payload.get("roles", {}):
        targets.update((HUD_DEPLOYMENT_PATHS['hud_signature'], PERFORMANCE_DEPLOYMENT_PATHS['performance_signature']))
    if {SHARED_MANIFEST_ROLE, TOOLKIT_ROLE}.intersection(payload.get("roles", {})):
        # 旧整套证明仍须完整，旧文件名只能出现在前驱记录中。
        targets.update(native_deployment_paths(SPLIT_PLUGIN_LAYOUT, TRAINING_DEPLOYMENT_PATHS).values())
        if TOOLKIT_ROLE in payload["roles"]:
            targets.add(CALC_PRIVATE_MANIFEST_NAME)
    result: list[Mapping[str, str]] = []
    # 仅四件包可把带专用证明、无共用旁签的六件套用作整套清理前驱。
    old_six = set(native_deployment_paths(SPLIT_PLUGIN_LAYOUT, (
        SHARED_MANIFEST_ROLE, CALC_PRIVATE_MANIFEST_ROLE, "training_plugin",
    )).values())
    for item in declared:
        if (not isinstance(item, dict) or not item.keys() <= targets
                or not (is_complete_signed_deployment_set(item.keys())
                        or (TOOLKIT_ROLE in payload["roles"] and item.keys() == old_six))):
            raise ValueError("upgrade_from_sets complete layout")
        if any(not isinstance(value, str) or not _HASH.fullmatch(value) for value in item.values()):
            raise ValueError("upgrade_from_sets SHA256")
        cohort = {name: value.casefold() for name, value in item.items()}
        if cohort in result:
            raise ValueError("upgrade_from_sets duplicate")
        result.append(MappingProxyType(cohort))
    return tuple(result)


def _validate_x64_dll(path: Path) -> None:
    # 只核对架构与节区边界，不加载 DLL，也不要求版本资源。
    import os
    import struct

    with path.open("rb") as stream:
        head = stream.read(64)
        if len(head) != 64 or head[:2] != b"MZ":
            raise ValueError("missing DOS header")
        stream.seek(int.from_bytes(head[60:], "little"))
        pe = stream.read(26)
        if (len(pe) != 26 or pe[:6] != b"PE\0\0\x64\x86" or pe[24:] != b"\x0b\x02"
                or not int.from_bytes(pe[22:24], "little") & 0x2000):
            raise ValueError("not an x64 DLL")
        count = int.from_bytes(pe[6:8], "little")
        offset = int.from_bytes(pe[20:22], "little")
        if not 1 <= count <= 96 or offset < 112:
            raise ValueError("invalid section table")
        stream.seek(offset - 2, 1)
        length = os.fstat(stream.fileno()).st_size
        for _ in range(count):
            section = stream.read(40)
            if len(section) != 40 or sum(struct.unpack_from("<II", section, 16)) > length:
                raise ValueError("truncated section")


def _validate_split_protection(root: Path, roles: dict, files: dict, digests: dict, payload: dict) -> None:
    """Bind every new delivery DLL to its upstream checked protection and notice."""
    relative = Path(roles["capture_source"]).with_name("capture-component.json").as_posix()
    if relative not in files:
        raise ValueError("missing protected component metadata")
    metadata = json.loads((root / relative).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(metadata, dict):
        raise ValueError("protected component metadata")
    if (metadata.get("layout") != SPLIT_PLUGIN_LAYOUT or
            metadata.get("sourceTreeSha256") != digests["capture"]):
        raise ValueError("protected component input identity")
    protection = metadata.get("protection", {})
    if not isinstance(protection, dict):
        raise ValueError("protected component metadata")
    if protection.get("tool") != "VMProtect" or not _HASH.fullmatch(protection.get("policy_sha256", "")):
        raise ValueError("protected component policy")
    binaries = protection.get("binaries", {})
    dll_roles = ("host", "user_plugin", "capture_plugin", "hud_plugin", "performance_plugin") + (("training_plugin",) if "training_plugin" in roles else ())
    toolkit = TOOLKIT_ROLE in roles
    if toolkit:
        dll_roles = tuple(TOOLKIT_PATHS)
        base = Path(roles["host"]).parent
        if (any(Path(roles[role]) != base / name for role, name in TOOLKIT_PATHS.items())
                or not isinstance(metadata.get("files"), dict)
                or set(metadata["files"]) != set(TOOLKIT_PATHS.values())):
            raise ValueError("toolkit role paths")
        if (roles[TOOLKIT_ROLE] != relative or metadata.get("pluginPolicy") != TOOLKIT_POLICY
                or metadata.get("sourceCommit") != payload["source_commits"]["capture"]
                or metadata.get("configuration") != "Release" or metadata.get("protection") != payload.get("protection")
                or metadata.get("noticeSha256") != files[roles["capture_source"]]
                or metadata.get("licenseSha256") != files[roles["capture_license"]]):
            raise ValueError("toolkit release provenance")
    expected_names = {Path(roles[role]).name for role in dll_roles}
    if not isinstance(binaries, dict) or set(binaries) != expected_names:
        raise ValueError("all delivery DLLs require protection")
    for role in dll_roles:
        path = roles[role]
        name = Path(path).name
        record = binaries[name]
        if not isinstance(record, dict):
            raise ValueError("DLL protection record")
        options = ["StripDebugInfo"]
        if toolkit and role != "host":
            options.append("Pack")
        profile = "selected-functions-v1"
        if (record.get("sha256") != files[path] or type(record.get("functions")) is not int or
                record["functions"] <= 0 or record.get("profile") != {"name": profile, "options": options}):
            raise ValueError("DLL protection identity/profile")
        if toolkit:
            # 上游 Toolkit 将授权说明随包交付，不冒充旧版嵌入式声明；逐件核对保护回执。
            if (record.get("packed") is not (role != "host")
                    or not _HASH.fullmatch(record.get("receipt_sha256", ""))
                    or not _HASH.fullmatch(record.get("original_sha256", ""))
                    or record["original_sha256"] == files[path]
                    or metadata["files"].get(TOOLKIT_PATHS[role]) != {
                        "size": payload["file_sizes"][path], "sha256": files[path]}):
                raise ValueError("toolkit protected file")
            continue
        notice = record.get("notice", {})
        if not isinstance(notice, dict):
            raise ValueError("DLL embedded notice")
        if (notice.get("schema") != "nte.component-notice/1" or notice.get("component") != Path(name).stem or
                any(not isinstance(notice.get(key), str) or not notice[key]
                    for key in ("purpose", "authorization", "prohibited_use", "license_boundary"))):
            raise ValueError("DLL embedded notice identity")


def _validate_shared_manifest(root, roles, sizes, files, paths, capabilities) -> None:
    from src.integrations.components._component_records import MIN_SHARED_VERSIONS
    from src.integrations.components._shared_approval_binding import (
        authenticate_calc_shared_manifest, read_bounded_proof_file,
    )
    from src.integrations.components._shared_market_offer import MAX_MARKET_CATALOG
    from src.integrations.components.shared_catalog_discovery import SHARED_CATALOG_NAME

    relative = roles[SHARED_MANIFEST_ROLE]
    if Path(relative) != Path(roles["host"]).with_name(SHARED_CATALOG_NAME):
        raise ValueError("shared manifest must accompany host")
    raw = read_bounded_proof_file(root / relative, limit=MAX_MARKET_CATALOG)
    if (len(raw), hashlib.sha256(raw).hexdigest()) != (sizes[relative], files[relative]):
        raise ValueError("shared manifest bytes changed")
    manifest = authenticate_calc_shared_manifest(raw)
    if not manifest.records or not capabilities <= manifest.capabilities:
        raise ValueError("missing shared component records or capabilities")
    expected = {path: (sizes[roles[role]], files[roles[role]]) for role, path in paths.items()
                if path in MIN_SHARED_VERSIONS}
    if manifest.members != expected or not all(
        r.meets(MIN_SHARED_VERSIONS[k]) for k, r in manifest.records.items()
    ):
        raise ValueError("shared manifest members do not match delivery")


def _validate_private_manifest(root, roles, sizes, files, paths) -> bool:
    proof_path = roles[CALC_PRIVATE_MANIFEST_ROLE]
    raw = read_calc_private_manifest(root / proof_path)
    if (len(raw), hashlib.sha256(raw).hexdigest()) != (sizes[proof_path], files[proof_path]):
        raise ValueError("private proof bytes changed")
    expected = {paths[role]: (sizes[roles[role]], files[roles[role]])
                for role in ('hud_plugin', 'performance_plugin')}
    from src.integrations.components._component_records import MIN_PRIVATE_VERSIONS

    identities, records = private_manifest_details(raw)
    if identities != expected or any(not r.meets(MIN_PRIVATE_VERSIONS[k]) for k, r in records.items()):
        raise ValueError("private proof members do not match delivery")
    host = roles['host']
    if not authenticated_host_supports_private_manifest(root / host, (sizes[host], files[host])):
        raise ValueError("delivered host cannot verify the private manifest")
    return bool(records)


def _verify_members(root, files, sizes, toolkit, *, skip_relatives=frozenset(), loader_relative=None):
    target_files = [relative for relative in files if relative not in skip_relatives]

    def verify(relative):
        path = _file_path(root, relative)
        if path is None:
            raise ValueError("file path/hash")
        if not path.is_file():
            return relative, "missing"
        try:
            with path.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            size = path.stat().st_size
        except OSError as error:
            if loader_relative is not None and relative == loader_relative:
                winerror = getattr(error, "winerror", None)
                if isinstance(error, FileNotFoundError) or winerror == 2:
                    return relative, "missing"
                return relative, "blocked"
            raise
        if size != sizes[relative] or actual != files[relative]:
            return relative, "mismatch"
        return relative, "ok"

    if not toolkit or len(target_files) < 32:
        yield from map(verify, target_files)
        return
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="bundle-check") as pool:
        yield from pool.map(verify, target_files)


def _inspect_native_plugin_payload(
    root: Path, manifest: Path, payload: object, *,
    text_catalog: TextCatalog | None = None,
    include_loader: bool = False,
) -> NativePluginBundleInspection:
    files, roles, sizes, digests, commits = {}, {}, {}, {}, {}
    capabilities = frozenset()
    capture_protocol = None
    predecessors = MappingProxyType({})
    predecessor_sets = ()
    individual_private_proofs = False
    issues = []
    loader_issues = []
    layout = NATIVE_PLUGIN_LAYOUT
    try:
        if not isinstance(payload, dict) or payload.get("layout") not in NATIVE_PLUGIN_LAYOUTS:
            raise ValueError("layout")
        layout = payload["layout"]
        deployment_paths = native_deployment_paths(layout, payload.get("roles", {}))
        required_roles = REQUIRED_NATIVE_PLUGIN_ROLES | deployment_paths.keys()
        toolkit = TOOLKIT_ROLE in payload.get("roles", {})
        if toolkit:
            required_roles = required_roles | {TOOLKIT_ROLE}
            if layout != SPLIT_PLUGIN_LAYOUT or payload.get("plugin_policy") != TOOLKIT_POLICY:
                raise ValueError("toolkit layout and policy")
        elif layout in HOT_PLUGIN_LAYOUTS and payload.get("plugin_policy") != "calc-publisher-rsa3072-sha256-v1":
            raise ValueError("publisher policy")
        predecessors = native_upgrade_predecessors(payload)
        predecessor_sets = native_upgrade_predecessor_sets(payload)
        if type(payload.get("protocol_version")) is not int or payload["protocol_version"] != 1:
            raise ValueError("manifest protocol")
        if type(payload.get("capture_protocol_version")) is not int or payload["capture_protocol_version"] != 1:
            raise ValueError("capture protocol")
        capture_protocol = 1
        declared, declared_roles = payload.get("files"), payload.get("roles")
        declared_sizes = payload.get("file_sizes")
        declared_commits, declared_digests = payload.get("source_commits"), payload.get("input_digests")
        raw_capabilities = payload.get("capabilities")
        if not isinstance(declared, dict) or not declared or not isinstance(declared_sizes, dict) or set(declared_sizes) != set(declared):
            raise ValueError("files and sizes")
        if not isinstance(declared_roles, dict) or not required_roles.issubset(declared_roles):
            raise ValueError("required roles")
        if not isinstance(declared_commits, dict) or not {"capture", "core"}.issubset(declared_commits) or any(
            not isinstance(key, str) or not key.strip() or not isinstance(value, str) or not _COMMIT.fullmatch(value)
            for key, value in declared_commits.items()
        ):
            raise ValueError("source commits")
        if not isinstance(declared_digests, dict) or set(declared_digests) != {"capture", "core"} or any(
            not isinstance(value, str) or not _HASH.fullmatch(value) for value in declared_digests.values()
        ):
            raise ValueError("input digests")
        if not isinstance(raw_capabilities, list) or any(not isinstance(value, str) or not value.strip() for value in raw_capabilities):
            raise ValueError("capabilities")
        if len(set(raw_capabilities)) != len(raw_capabilities) or not NATIVE_PLUGIN_CAPABILITIES.issubset(raw_capabilities):
            raise ValueError("required capabilities")
        capabilities = frozenset(raw_capabilities)
        shared_manifest = SHARED_MANIFEST_ROLE in declared_roles
        if toolkit:
            private = {CALC_PRIVATE_MANIFEST_ROLE, *HUD_DEPLOYMENT_PATHS, *PERFORMANCE_DEPLOYMENT_PATHS}
            retired = {Path(n).name.casefold() for n in RETIRED_PATHS}
            if (shared_manifest or private.intersection(declared_roles) or any(Path(p).name.casefold() in retired for p in declared)
                    or not {"hud.configure.v1", "performance.overlay.v1", "calc.quick_wheel.v2"} <= capabilities):
                raise ValueError("mixed toolkit delivery")
        if shared_manifest and (layout != SPLIT_PLUGIN_LAYOUT or (not toolkit and CALC_PRIVATE_MANIFEST_ROLE not in declared_roles)
                                or SHARED_SIDECAR_ROLES & declared_roles.keys()):
            raise ValueError("conflicting shared plugin delivery formats")
        training_roles = {"training_plugin"} if shared_manifest or toolkit else TRAINING_DEPLOYMENT_PATHS.keys()
        if capabilities & {'calc.quick_wheel.v1', 'calc.quick_wheel.v2'} and not training_roles <= declared_roles.keys():
            raise ValueError('quick wheel capability requires verified training plugin')
        private_manifest = CALC_PRIVATE_MANIFEST_ROLE in deployment_paths
        performance_proof = CALC_PRIVATE_MANIFEST_ROLE if private_manifest else 'performance_signature'
        if 'performance.trace.v1' in capabilities and not {'performance_plugin', performance_proof} <= declared_roles.keys():
            raise ValueError('performance capability requires signed plugin')
        if private_manifest and {'hud_signature', 'performance_signature'} & declared_roles.keys():
            raise ValueError('two different private plugin trust policies declared')
        if not private_manifest and CALC_PRIVATE_MANIFEST_ROLE in declared_roles:
            raise ValueError('private plugin proof requires the split layout')
        commits = {key: value.casefold() for key, value in declared_commits.items()}
        digests = {key: value.casefold() for key, value in declared_digests.items()}
        seen = set()
        for relative, expected in declared.items():
            size = declared_sizes[relative]
            if not isinstance(relative, str) or relative.casefold() in seen or not isinstance(expected, str) or not _HASH.fullmatch(expected):
                raise ValueError("file path/hash")
            if type(size) is not int or size < 0:
                raise ValueError("file size")
            seen.add(relative.casefold())
            files[relative], sizes[relative] = expected.casefold(), size
        loader_relative = declared_roles.get("loader") if isinstance(declared_roles.get("loader"), str) else None
        # D3D12 与 Core 路径完全不碰可选 Mod Loader 文件，避免被杀软隔离/拦截时误报。
        skip_relatives = frozenset({loader_relative}) if (not include_loader and loader_relative is not None) else frozenset()
        # 各文件独立核验，错误按清单顺序归集。每次启动重新读盘，不跨连接缓存结果。
        for relative, result in _verify_members(
            root, files, sizes, toolkit,
            skip_relatives=skip_relatives,
            loader_relative=loader_relative if include_loader else None,
        ):
            if result == "missing":
                if loader_relative is not None and relative == loader_relative:
                    loader_issues.append(localized_text(
                        text_catalog,
                        "integration.plugin_bundle.issue.loader_missing",
                        "未找到可选组件 {relative}（可能已被安全软件隔离或删除）。",
                        relative=relative,
                    ))
                else:
                    issues.append(localized_text(
                        text_catalog,
                        "integration.plugin_bundle.issue.missing_file",
                        "原生整包缺少文件：{relative}",
                        relative=relative,
                    ))
            elif result == "blocked":
                loader_issues.append(localized_text(
                    text_catalog,
                    "integration.plugin_bundle.issue.loader_missing",
                    "未找到可选组件 {relative}（可能已被安全软件隔离或删除）。",
                    relative=relative,
                ))
            elif result == "mismatch":
                issues.append(localized_text(
                    text_catalog,
                    "integration.plugin_bundle.issue.mismatch",
                    "原生整包文件大小或哈希不匹配：{relative}",
                    relative=relative,
                ))
        for role, relative in declared_roles.items():
            if not isinstance(role, str) or not isinstance(relative, str) or relative not in files:
                raise ValueError("role binding")
            roles[role] = relative
        if len({roles[role] for role in required_roles}) != len(required_roles):
            raise ValueError("shared required role file")
        for role, filename in {**deployment_paths, "core": "nte-core.exe"}.items():
            relative = roles[role]
            if Path(relative).name != Path(filename).name or sizes[relative] <= 0:
                raise ValueError("program identity")
        if layout == SPLIT_PLUGIN_LAYOUT:
            _validate_split_protection(root, roles, files, digests, payload)
        if toolkit:
            for role in TOOLKIT_PATHS:
                _validate_x64_dll(root / roles[role])
        if shared_manifest:
            _validate_shared_manifest(root, roles, sizes, files, deployment_paths, capabilities)
        if private_manifest:
            individual_private_proofs = _validate_private_manifest(root, roles, sizes, files, deployment_paths)
    except (OSError, UnicodeError, ValueError, TypeError):
        issues.append(localized_text(
            text_catalog,
            "integration.plugin_bundle.issue.invalid_manifest",
            "原生采集整包清单的布局、来源、输入摘要、能力或文件声明无效。",
        ))
    return NativePluginBundleInspection(
        manifest, MappingProxyType(files), MappingProxyType(roles), tuple(issues), layout=layout,
        file_sizes=MappingProxyType(sizes), input_digests=MappingProxyType(digests),
        source_commits=MappingProxyType(commits), capture_protocol_version=capture_protocol,
        native_capabilities=capabilities, upgrade_from=predecessors, upgrade_from_sets=predecessor_sets,
        individual_private_proofs=individual_private_proofs, loader_issues=tuple(loader_issues),
        loader_checked=include_loader,
    )


def inspect_native_plugin_bundle(
    application_root: str | Path, *, text_catalog: TextCatalog | None = None,
    include_loader: bool = False,
) -> NativePluginBundleInspection:
    """Return declared file facts; never fall back to legacy DLLs or runtime readiness."""
    root = Path(application_root).expanduser().resolve()
    source = root / "third_party/native-capture/component-bundle.json"
    manifest = source if source.exists() else root / "component-bundle.json"
    if not manifest.is_file():
        return NativePluginBundleInspection(manifest, MappingProxyType({}), MappingProxyType({}),
                                            (localized_text(
                                                text_catalog,
                                                "integration.plugin_bundle.issue.bundle_missing",
                                                "缺少 原生采集整包 component-bundle.json；尚无可核对的新组件交付。",
                                            ),))
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, ValueError):
        return NativePluginBundleInspection(manifest, MappingProxyType({}), MappingProxyType({}),
                                            (localized_text(
                                                text_catalog,
                                                "integration.plugin_bundle.issue.bundle_unreadable",
                                                "无法读取有效的 原生采集整包清单。",
                                            ),))
    return _inspect_native_plugin_payload(
        root, manifest, payload, text_catalog=text_catalog, include_loader=include_loader,
    )


def resolve_bundled_native_core(application_root: str | Path) -> Path:
    return resolve_native_session_bundle(application_root)[0]


def resolve_native_session_bundle(application_root: str | Path) -> tuple[Path, frozenset[str]]:
    """同一次整包核验给出 Core 路径与四件版预期；不替代连接握手。"""
    from src.integrations.components.game_component_bundle import inspect_game_component_bundle

    root = Path(application_root).expanduser().resolve()
    inspection = inspect_game_component_bundle(root)
    if not inspection.ready:
        raise ValueError("原生配套 Core 不可用：" + "；".join(inspection.issues))
    expected = inspection.native_capabilities if TOOLKIT_ROLE in inspection.roles else frozenset()
    return root / inspection.roles["core"], expected
