# 只读核对当前游戏已登记的组件文件；不启动 Loader，不接管或改写其工作区。
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as w
from pathlib import Path
import os
import re
import stat

from src.integrations.components._toolkit_pe import _read_resource
from src.integrations.components.inspection import toolkit_directory_clear
from src.integrations.components.native_plugin_bundle import TOOLKIT_MINIMUMS, TOOLKIT_PATHS
from src.integrations.components.native_update_intent import has_pending_native_update


def _component_paths(pid: int, game: Path) -> set[Path]:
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
        return set()
    paths = set()
    try:
        entry = Entry(size=ct.sizeof(Entry))
        if not first(handle, ct.byref(entry)) or entry.pid != pid or Path(entry.path) != game:
            return set()
        while following(handle, ct.byref(entry)):
            name = entry.name.casefold()
            if name == "d3d12.dll" or name.startswith("nte_plugin"):
                path = Path(entry.path)
                if entry.pid != pid or not path.is_absolute() or path.name.casefold() != name:
                    return set()
                paths.add(path)
        return paths if ct.get_last_error() == 18 else set()
    finally:
        close(handle)


def _compatible(paths: set[Path], pid: int) -> bool:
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
    for name, image in members.items():
        minimum = tuple(map(int, TOOLKIT_MINIMUMS[name].split(".")))
        if _read_resource(image, Path(name).name) < minimum:
            return False
    return not has_pending_native_update(root)


def live_loader_files(game_path: str, pid: int) -> bool:
    if os.name != "nt" or pid <= 0:
        return False
    try:
        paths = _component_paths(pid, Path(game_path))
        return _compatible(paths, pid) and paths == _component_paths(pid, Path(game_path))
    except (OSError, ValueError):
        return False
