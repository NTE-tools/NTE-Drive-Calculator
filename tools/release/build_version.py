# 提供构建脚本共用的版本参数、交互选择与冻结态版本注入。
"""Shared build version selection and PyInstaller runtime-hook helpers."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Callable, Iterator

from src.app.version import windows_numeric_version
from tools import build_cli
from tools.release.managed_paths import plain_member_stat


_TEST_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+\.(?:T\d{6}|(?:\d{8}|\d{12})T)$")
_RELEASE_TRIPLET_RE = re.compile(r"^(\d+\.\d+\.\d+)(?:\.(?:T\d{6}|(?:\d{8}|\d{12})T))?$")
_RUNTIME_HOOK_REL = Path("version-hook") / "set_build_version.py"


@dataclass(frozen=True)
class ResolvedBuildVersion:
    """一次构建冻结的目标版本号及来源。"""

    version: str
    is_override: bool
    source: str  # "release" | "test_build" | "explicit" | "env" | "interactive" | "receipt"


def is_test_version(value: str) -> bool:
    """判断版本号是否为日期/分钟级测试版格式。"""
    return bool(_TEST_VERSION_RE.fullmatch(str(value).strip()))


def validate_build_version(value: str) -> str:
    """校验并返回标准化后的构建版本号；不接受空白、换行或非法后缀。"""
    cleaned = str(value).strip()
    if not cleaned:
        raise ValueError("版本号不能为空。")
    windows_numeric_version(cleaned)
    return cleaned


def make_test_version(base_version: str, *, now: datetime | None = None) -> str:
    """基于三段正式版本号生成分钟级测试版本号，例如 2.5.0.202612170105T。"""
    match = _RELEASE_TRIPLET_RE.fullmatch(str(base_version).strip())
    if not match:
        raise ValueError(f"无法从基线版本生成测试版本号：{base_version}")
    stamp = (now or datetime.now()).strftime("%Y%m%d%H%M")
    return validate_build_version(f"{match.group(1)}.{stamp}T")


def add_version_arguments(
    parser: argparse.ArgumentParser,
    *,
    allow_env_hint: bool = False,
) -> None:
    """向构建入口注册互斥的版本选择参数，保持默认行为兼容既有调用。"""
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--release",
        action="store_true",
        help="按 src/app/version.py 中的正式版本号构建，不触发交互选择。",
    )
    group.add_argument(
        "--test-build",
        action="store_true",
        help="自动生成分钟级测试版本号（如 2.5.0.202612170105T）；复用已有 onedir 时沿用其测试版本。",
    )
    version_help = "显式指定构建版本号（如 2.5.0 或 2.5.0.202612170105T），不触发交互选择。"
    if allow_env_hint:
        version_help += " 也可通过 APP_VERSION 环境变量指定。"
    group.add_argument("--version", default=None, help=version_help)


def can_prompt_interactively() -> bool:
    """在真实 TTY 或 PyCharm Run 控制台下允许交互选择；自动化与测试环境不阻塞。"""
    if build_cli.running_in_automation() or os.environ.get("NTE_TESTING"):
        return False
    stdin = sys.stdin
    if stdin is None or getattr(stdin, "closed", False):
        return False
    if bool(getattr(stdin, "isatty", lambda: False)()):
        return True
    # PyCharm 默认 Run 控制台使用管道而非 TTY，但支持标准输入交互。
    return os.environ.get("PYCHARM_HOSTED") == "1"


def read_receipt_version(receipt_path: Path | None) -> str | None:
    """尽力读取已有 onedir receipt 中记录的版本号；缺失或格式异常返回 None。"""
    if receipt_path is None or not receipt_path.is_file():
        return None
    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    if not isinstance(version, str):
        return None
    cleaned = version.strip()
    try:
        return validate_build_version(cleaned)
    except ValueError:
        return None


def _prompt_custom_version(input_fn: Callable[[str], str]) -> str:
    while True:
        sys.stdout.flush()
        raw = input_fn("请输入自定义版本号（如 2.5.0 或 2.5.0.202612170105T）：").strip()
        try:
            return validate_build_version(raw)
        except ValueError as exc:
            build_cli.warn(f"{exc} 请重新输入。")


def _prompt_build_version(
    *,
    base_version: str,
    test_version: str,
    existing_version: str | None,
    reuse_existing: bool,
    input_fn: Callable[[str], str],
) -> str:
    has_existing_test = bool(reuse_existing and existing_version and is_test_version(existing_version))
    if has_existing_test:
        assert existing_version is not None
        build_cli.info(f"检测到已有 onedir 测试版：{existing_version}")
        build_cli.info("请选择构建版本：")
        build_cli.info(f"  1. 测试版 - 复用当前 onedir ({existing_version}) [默认]")
        build_cli.info(f"  2. 正式版 ({base_version})")
        build_cli.info("  3. 自定义版本号")
        default_choice = "1"
    else:
        build_cli.info("请选择构建版本：")
        build_cli.info(f"  1. 正式版 ({base_version}) [默认]")
        if reuse_existing:
            build_cli.info(f"  2. 测试版（须先运行 build_exe.py --test-build；当前默认 {test_version}）")
        else:
            build_cli.info(f"  2. 测试版 ({test_version})")
        build_cli.info("  3. 自定义版本号")
        default_choice = "1"

    while True:
        sys.stdout.flush()
        choice = input_fn(f"请输入选项 [1/2/3]（直接回车选 {default_choice}）：").strip() or default_choice
        if choice == "1":
            return existing_version if has_existing_test and existing_version else base_version
        if choice == "2":
            if has_existing_test:
                return base_version
            if reuse_existing and existing_version and not is_test_version(existing_version):
                raise ValueError(
                    f"当前 onedir 构建版本为正式版 {existing_version}，"
                    "请先运行 build_exe.py --test-build 构建测试版 onedir。"
                )
            return test_version
        if choice == "3":
            return _prompt_custom_version(input_fn)
        build_cli.warn("无效选项，请输入 1、2 或 3。")


def resolve_build_version(
    *,
    base_version: str,
    release: bool = False,
    test_build: bool = False,
    explicit_version: str | None = None,
    env_var: str | None = None,
    receipt_path: Path | None = None,
    reuse_existing: bool = False,
    require_receipt_for_test_reuse: bool = False,
    now: datetime | None = None,
    interactive: bool | None = None,
    input_fn: Callable[[str], str] = input,
) -> ResolvedBuildVersion:
    """统一解析构建版本号：显式参数优先，否则交互终端可选、非交互默认正式版。"""
    normalized_base = validate_build_version(base_version)
    existing_version = read_receipt_version(receipt_path) if reuse_existing else None

    if explicit_version is not None:
        version = validate_build_version(explicit_version)
        return ResolvedBuildVersion(version=version, is_override=(version != normalized_base), source="explicit")

    if release:
        return ResolvedBuildVersion(version=normalized_base, is_override=False, source="release")

    if test_build:
        if reuse_existing:
            if existing_version is not None:
                if not is_test_version(existing_version):
                    raise ValueError(
                        f"当前 onedir 构建版本为正式版 {existing_version}，"
                        "请先运行 build_exe.py --test-build 构建测试版 onedir。"
                    )
                return ResolvedBuildVersion(
                    version=existing_version,
                    is_override=(existing_version != normalized_base),
                    source="receipt",
                )
            if require_receipt_for_test_reuse:
                raise ValueError(
                    "未找到已构建的测试版 onedir 清单（onedir-files.json），"
                    "请先运行 build_exe.py --test-build。"
                )
        version = make_test_version(normalized_base, now=now)
        return ResolvedBuildVersion(version=version, is_override=(version != normalized_base), source="test_build")

    if env_var:
        env_value = os.environ.get(env_var)
        if env_value and env_value.strip():
            version = validate_build_version(env_value)
            return ResolvedBuildVersion(version=version, is_override=(version != normalized_base), source="env")

    allow_prompt = can_prompt_interactively() if interactive is None else interactive
    if allow_prompt:
        test_version = make_test_version(normalized_base, now=now)
        chosen = _prompt_build_version(
            base_version=normalized_base,
            test_version=test_version,
            existing_version=existing_version,
            reuse_existing=reuse_existing,
            input_fn=input_fn,
        )
        return ResolvedBuildVersion(
            version=chosen,
            is_override=(chosen != normalized_base),
            source="interactive",
        )

    return ResolvedBuildVersion(version=normalized_base, is_override=False, source="release")


def write_version_runtime_hook(source_root: Path, build_dir: Path, version: str) -> Path:
    """在本次构建目录下生成 PyInstaller runtime hook，在不改源码文件的前提下注入版本号。"""
    validated = validate_build_version(version)
    hook_path = build_dir / _RUNTIME_HOOK_REL
    hook_dir = hook_path.parent
    try:
        dir_info = plain_member_stat(source_root, hook_dir)
    except FileNotFoundError:
        hook_dir.mkdir(parents=True, exist_ok=True)
        dir_info = plain_member_stat(source_root, hook_dir)
    if not stat.S_ISDIR(dir_info.st_mode):
        raise ValueError(f"版本注入钩子目录类型不符：{hook_dir}")
    try:
        file_info = plain_member_stat(source_root, hook_path)
    except FileNotFoundError:
        file_info = None
    if file_info is not None and not stat.S_ISREG(file_info.st_mode):
        raise ValueError(f"版本注入钩子输出不是普通文件：{hook_path}")
    content = (
        "# 由构建脚本自动生成，用于在冻结运行态注入本次构建版本号。\n"
        "import sys\n\n"
        f"sys._nte_build_version = {validated!r}\n"
    )
    hook_path.write_text(content, encoding="utf-8")
    return hook_path


@contextmanager
def noninteractive_child_build() -> Iterator[None]:
    """阻止父构建脚本调用子构建脚本时再次弹出交互提示。"""
    previous = os.environ.get("NTE_BUILD_NONINTERACTIVE")
    os.environ["NTE_BUILD_NONINTERACTIVE"] = "1"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("NTE_BUILD_NONINTERACTIVE", None)
        else:
            os.environ["NTE_BUILD_NONINTERACTIVE"] = previous
