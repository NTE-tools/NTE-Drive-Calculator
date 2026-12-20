# 在组件更新和发行前继承已验证的四件历史，签名旧套件只按整套保留。
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from src.integrations.components.native_plugin_bundle import (
    TOOLKIT_PATHS, TOOLKIT_ROLE, native_upgrade_predecessors, native_upgrade_predecessor_sets,
)
from tools.release.game_component_bundle_build import _unique
from tools.release.native_component_bundle_build import native_component_build_inputs

MANIFEST = "third_party/native-capture/component-bundle.json"
# ca431ac8 的 toolkit-pe-v1 已由旧版发行入口核验。只认这一份历史清单，不接受其他旧格式候选。
_PREVIOUS_PE_SHA256 = "fb1ef06fd0db506d7283c70757bebfb1268dfde26cc16fa62da3badc26971ef7"


def inherit_history(previous: dict, candidate: dict) -> dict:
    """输入均须通过整包校验；不从用户目录或任意 DLL 推断可信历史。"""
    if any(TOOLKIT_ROLE not in p["roles"] for p in (previous, candidate)):
        raise ValueError("组件布局切换需要单独审查")
    merged = copy.deepcopy(candidate)
    existing = native_upgrade_predecessors(candidate)
    required = {path: list(values) for path, values in native_upgrade_predecessors(previous).items()}
    for role, path in TOOLKIT_PATHS.items():
        old = previous["files"][previous["roles"][role]].lower()
        new = candidate["files"][candidate["roles"][role]].lower()
        if old != new:
            required.setdefault(path, []).append(old)
    for path, hashes in required.items():
        missing = sorted(set(hashes).difference(existing.get(path, ())))
        if missing:
            merged.setdefault("upgrade_from", {}).setdefault(path, []).extend(missing)
    cohorts = native_upgrade_predecessor_sets(candidate)
    for cohort in native_upgrade_predecessor_sets(previous):
        if cohort not in cohorts:
            merged.setdefault("upgrade_from_sets", []).append(dict(cohort))
    native_upgrade_predecessors(merged)
    native_upgrade_predecessor_sets(merged)
    return merged


def _validated(root: Path) -> dict:
    native_component_build_inputs(root)
    return json.loads((root / MANIFEST).read_bytes(), object_pairs_hook=_unique)


def _validated_previous(root: Path) -> dict:
    raw = (root / MANIFEST).read_bytes()
    if hashlib.sha256(raw).hexdigest() != _PREVIOUS_PE_SHA256:
        return _validated(root)
    # 仅用于 Git 历史归档。清单固定了每个成员的路径、大小及摘要，不能只核对四件 DLL。
    payload = json.loads(raw, object_pairs_hook=_unique)
    members = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    if members != set(payload["files"]) | {MANIFEST}:
        raise ValueError("旧组件整包文件集合不一致")
    for name, expected in payload["files"].items():
        path = root / name
        if path.stat().st_size != payload["file_sizes"][name]:
            raise ValueError("旧组件文件大小不一致")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected.lower():
                raise ValueError("旧组件文件摘要不一致")
    return payload


def _previous(root: Path, current: dict) -> dict:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=root)

    # 未提交的候选对照 HEAD；提交后对照最近一次清单变更的第一父提交。
    revision = git("rev-parse", "HEAD").decode().strip()
    if json.loads(git("show", f"{revision}:{MANIFEST}"), object_pairs_hook=_unique) == current:
        change = git("log", "--first-parent", "-1", "--format=%H", revision, "--", MANIFEST)
        revision = git("rev-parse", "--verify", change.decode().strip() + "^1").decode().strip()
    archive = git("archive", "--format=tar", revision, "--", "third_party/native-capture", "third_party/mod-loader")
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        if any(not (member.isfile() or member.isdir()) for member in tar):
            raise ValueError("旧组件包含非普通文件")
        tar.extractall(tmp, filter="data")
        return _validated_previous(Path(tmp))


def check_history(root: Path, *, write: bool = False) -> bool:
    path = root / MANIFEST
    original = path.read_bytes()
    current = _validated(root)
    merged = inherit_history(_previous(root, current), current)
    if merged == current:
        return False
    if not write:
        raise ValueError("组件历史缺失，请运行 python -m tools.release.component_history --write 后复核")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / path.name
        stage.write_bytes((json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode())
        if path.read_bytes() != original:
            raise ValueError("组件清单已变化")
        os.replace(stage, path)
        try:
            _validated(root)
        except BaseException:
            stage.write_bytes(original)
            os.replace(stage, path)
            raise
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="核对已验证的 Calc 共用组件历史")
    parser.add_argument("--write", action="store_true", help="补齐缺失的已审查历史")
    changed = check_history(Path(__file__).resolve().parents[2], write=parser.parse_args().write)
    print("history updated" if changed else "history OK")
