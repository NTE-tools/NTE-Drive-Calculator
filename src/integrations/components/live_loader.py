# 只读核对当前游戏已登记的组件文件；不启动 Loader，不接管或改写其工作区。
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as w
from pathlib import Path
import os
import re
import stat

from src.integrations.components._shared_approval_binding import _bounded_digest, _plain
from src.integrations.components.inspection import toolkit_directory_clear
from src.integrations.components.native_plugin_bundle import TOOLKIT_PATHS, TOOLKIT_ROLE
from src.integrations.components.native_update_intent import has_pending_native_update


def _same_game_image(path: Path, game: Path) -> bool:
    # 设置保存的是解析后的路径，系统快照可能保留启动器使用的目录别名。
    if path == game:
        return True
    return (path.is_absolute() and path.name.casefold() == game.name.casefold()
            and path.resolve(strict=True) == game.resolve(strict=True) and path.samefile(game))


def _component_paths(pid: int, game: Path) -> set[Path] | None:
    """只取系统模块清单中的文件路径。无法确认唯一游戏映像时不推测安装位置。"""
    class Entry(ct.Structure):
        _fields_ = [
            ("size", w.DWORD), ("module", w.DWORD), ("pid", w.DWORD),
            ("global_count", w.DWORD), ("local_count", w.DWORD),
            ("base", ct.c_void_p), ("length", w.DWORD), ("handle", w.HMODULE),
            ("name", w.WCHAR * 256), ("path", w.WCHAR * 260),
        ]

    api = ct.WinDLL("kernel32", use_last_error=True)
    snapshot = api.CreateToolhelp32Snapshot
    snapshot.argtypes, snapshot.restype = [w.DWORD, w.DWORD], w.HANDLE
    first, following = api.Module32FirstW, api.Module32NextW
    for step in (first, following):
        step.argtypes, step.restype = [w.HANDLE, ct.POINTER(Entry)], w.BOOL
    close = api.CloseHandle
    close.argtypes, close.restype = [w.HANDLE], w.BOOL
    handle = snapshot(8, pid)  # TH32CS_SNAPMODULE
    if handle == ct.c_void_p(-1).value:
        return None
    paths = set()
    try:
        entry = Entry(size=ct.sizeof(Entry))
        if not first(handle, ct.byref(entry)):
            return None
        if entry.pid != pid or not _same_game_image(Path(entry.path), game):
            return set()
        while following(handle, ct.byref(entry)):
            name = entry.name.casefold()
            if name == "d3d12.dll" or name.startswith("nte_plugin"):
                path = Path(entry.path)
                if entry.pid != pid or not path.is_absolute() or path.name.casefold() != name:
                    return set()
                paths.add(path)
        return paths if ct.get_last_error() == 18 else None
    finally:
        close(handle)


def _compatible(paths: set[Path], pid: int, bundle) -> bool:
    if not bundle.ready or TOOLKIT_ROLE not in bundle.roles:
        return False
    # 只接受同一宿主的实际载入副本。市场缓存更新后，原始 DLL 可能已经不是本场版本。
    members = {}
    for role, relative in TOOLKIT_PATHS.items():
        if role == "host":
            continue
        stem = re.escape(Path(relative).stem)
        matches = [p for p in paths if re.fullmatch(
            rf"{stem}-{pid}-[0-9]+-[0-9]+\.dll", p.name, re.IGNORECASE)]
        if len(matches) != 1:
            return False
        members[relative] = matches[0]
    root = next(iter(members.values())).parent.parent.parent
    if not root.is_absolute() or root.drive.startswith("\\\\"):
        return False
    plugins = root / "plugins"
    cache = plugins / ".loaded"
    if any(p.parent != cache for p in members.values()):
        return False
    host = TOOLKIT_PATHS["host"]
    members[host] = root / host
    if members[host] not in paths or has_pending_native_update(root) or not toolkit_directory_clear(root):
        return False
    for path in (root, plugins, cache, *members.values()):
        if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    for role, name in TOOLKIT_PATHS.items():
        source = bundle.roles[role]
        size, digest = bundle.file_sizes[source], bundle.files[source]
        image = members[name]
        before = _plain(image)
        if before.st_size != size:
            return False
        with image.open("rb") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())) or _bounded_digest(stream, size) != digest:
                return False
        if not os.path.samestat(before, _plain(image)):
            return False
    return not has_pending_native_update(root)


def live_loader_files(game_path: str, pid: int, bundle) -> bool | None:
    """仅 True 为本轮复用凭据；快照变动或读取中断留待下一轮，绝不沿用上次结论。"""
    if os.name != "nt" or pid <= 0:
        return False
    try:
        paths = _component_paths(pid, Path(game_path))
        if paths is None:
            return None
        compatible = _compatible(paths, pid, bundle)
        return compatible if paths == _component_paths(pid, Path(game_path)) else None
    except OSError:
        return None
    except (ValueError, RuntimeError):
        return False
