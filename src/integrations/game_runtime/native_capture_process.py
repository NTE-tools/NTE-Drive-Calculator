# 只读定位唯一游戏进程，为增强战报建立明确的连接目标。
"""Resolve the native capture target without attaching to or modifying it."""

from __future__ import annotations

from contextlib import ExitStack
import ctypes
from functools import cache
from ctypes import wintypes
import os

from src.integrations.native_core.nte_core_protocol import NteCoreProcessError


def _matching_pids(executable: str) -> list[int]:
    if os.name != "nt":
        return []

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    snapshot.restype = wintypes.HANDLE
    first, following = kernel.Process32FirstW, kernel.Process32NextW
    for function in (first, following):
        function.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        function.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise NteCoreProcessError("无法读取游戏进程列表。")
    matches: list[int] = []
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        found = first(handle, ctypes.byref(entry))
        while found:
            if entry.szExeFile.casefold() == executable.casefold():
                matches.append(int(entry.th32ProcessID))
            found = following(handle, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise NteCoreProcessError("读取游戏进程列表失败。")
    finally:
        close(handle)
    return matches


def dps_running() -> bool | None:
    """仅识别 DPS 桌面端，不把共用 Core、Loader 或检测失败当作进程状态。"""
    try:
        return bool(_matching_pids("nte-dps-tool.exe"))
    except (NteCoreProcessError, OSError):
        return None


def _native_game_identity() -> tuple[int, int] | None:
    matches = _matching_pids("htgame.exe")
    if not matches:
        return None
    if len(matches) != 1:
        raise NteCoreProcessError("检测到多个游戏进程，请保留一个后再开始增强采集。")
    pid = matches[0]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    open_process = kernel.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    process = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        raise NteCoreProcessError("无法核对游戏进程身份，未启动本场采集。")
    times = kernel.GetProcessTimes
    times.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    times.restype = wintypes.BOOL
    values = [wintypes.FILETIME() for _ in range(4)]
    try:
        if not times(process, *(ctypes.byref(value) for value in values)):
            raise NteCoreProcessError("无法核对游戏进程创建时间，未启动本场采集。")
    finally:
        close(process)
    creation = (values[0].dwHighDateTime << 32) | values[0].dwLowDateTime
    return pid, creation


def native_game_pid() -> int | None:
    """Resolve the game without requiring the replaceable capture plugin's pipe."""
    identity = _native_game_identity()
    return identity[0] if identity is not None else None


class NativeBattleInUse(RuntimeError):
    """本场游戏已有工具先取得战报采集权，不是连接错误。"""


def reserve_native_battle() -> ExitStack:
    """与 Toolkit 共同使用同一游戏的存在标记，不等待、不抢占，进程退出自动释放。"""
    release = ExitStack()
    pid = native_game_pid()
    if pid is None:
        return release  # 未启动游戏的提示沿用原来的连接流程。
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexExW
    create.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    # 只用对象存在性，不取得线程所有权；申请和收尾可在不同线程执行。
    ctypes.set_last_error(0)
    handle = create(None, rf"Local\NTE.BattleCapture.v1.{pid}", 0, 0x00100000)  # SYNCHRONIZE
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    if error == 183:  # ERROR_ALREADY_EXISTS
        close(handle)
        raise NativeBattleInUse()
    release.callback(close, handle)
    return release


@cache
def _dps_probe_api():
    # 轮询只缓存 API；持有互斥量句柄会阻止异常退出后自动恢复。
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    probe = kernel.OpenMutexW
    probe.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    probe.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    return probe, close


def dps_battle_requested(pid: int) -> bool:
    """只查同一游戏的 DPS 战报请求，不创建对象、不接管互斥锁。"""
    probe, close = _dps_probe_api()
    handle = probe(0x00100000, False, rf"Local\NTE.DpsBattle.v1.{pid}")
    if not handle:
        return False  # 不可核验的请求不能停止本地业务。
    close(handle)
    return True


def native_capture_game_pid() -> int | None:
    identity = _native_game_identity()
    if identity is None:
        return None
    pid, creation = identity
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    wait = kernel.WaitNamedPipeW
    wait.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    wait.restype = wintypes.BOOL
    if wait(rf"\\.\pipe\nte.capture.v1.{pid}.{creation}", 1):
        return pid
    error = ctypes.get_last_error()
    if error == 2:  # ERROR_FILE_NOT_FOUND: no native provider for this process.
        return None
    if error in (5, 121, 231):  # Exists but denied, timed out or busy: surface handshake failure.
        return pid
    raise NteCoreProcessError("无法确定增强采集组件状态，未启动本场采集。")
