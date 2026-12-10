# 记录签名整包冷更新的未决状态；本地记录只触发保留，不授予自动恢复权限。
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
import stat
from typing import Mapping

from src.domain.localization.catalog import localized_text

BACKUP_PREFIX = '.nte-deploy-backup-'
INTENT_FILE = 'cold-update.json'
TOOLKIT_INTENT_FILE = '.nte-shared-switch'
DIRECTORY_LOCK_FILE = '.nte-proxy.lock'
_REPARSE_POINT = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)


class NativeDirectoryBusy(OSError):
    """当前未取得组件目录的操作权。"""


def has_pending_native_update(directory: Path) -> bool:
    """只观测约定目录和记录是否存在，不读取任意文件内容或信任记录字段。"""
    try:
        for entry in directory.iterdir():
            name = entry.name.casefold()
            if name == TOOLKIT_INTENT_FILE:
                return True  # 不读取、不信任、不删除另一程序的更新记录。
            if not name.startswith(BACKUP_PREFIX):
                continue
            try:
                info = entry.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE_POINT:
                    return True
                # 即使目录启用了大小写敏感，异形记录也只触发保留，与 Toolkit 一致。
                if any(child.name.casefold() == INTENT_FILE for child in entry.iterdir()):
                    return True
            except FileNotFoundError:
                return True
    except FileNotFoundError:
        return False
    except OSError:
        # 无权限核对时也不授予升级或清理权限。
        return True
    return False


def _open_windows_lock(path: Path) -> int:
    import ctypes
    from ctypes import wintypes
    import msvcrt

    create = ctypes.WinDLL('kernel32', use_last_error=True).CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    # 只允许读写共享，不允许出锁前更换文件；打开重解析点本身，不跟随链接。
    handle = create(str(path), 0xC0000000, 0x3, None, 4, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except OSError:
        close = ctypes.WinDLL('kernel32', use_last_error=True).CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        close(handle)
        raise


@contextmanager
def native_directory_lease(directory: Path):
    """与 Toolkit 共用锁文件；不写锁内容、不删锁，进程退出释放锁。"""
    path = directory / DIRECTORY_LOCK_FILE
    fd = None
    try:
        if os.name == 'nt':
            fd = _open_windows_lock(path)
        else:
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE_POINT:
            raise OSError('native component lock is not a plain file')  # ui-text: internal
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # 与 Toolkit 的整文件锁重叠，空文件也锁首字节。
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if fd is not None:
            os.close(fd)
        raise NativeDirectoryBusy('could not lock component directory') from error  # ui-text: internal
    try:
        yield
    finally:
        os.close(fd)


def write_native_update_intent(
    marker: Path, originals: Mapping[str, str | None], expected: Mapping[str, str],
) -> None:
    with marker.open('x', encoding='utf-8') as stream:
        json.dump({'schema': 1, 'previous': dict(originals), 'selected': dict(expected)}, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())


def native_update_pending_detail(directory: Path | None = None) -> str:
    if directory is not None:
        try:
            (directory / TOOLKIT_INTENT_FILE).lstat()
        except OSError:
            pass
        else:
            return localized_text(
                None, 'integration.native_cleanup.toolkit_switch_pending',
                'Toolkit 的共用组件切换尚未收尾，已保留现场文件。',
            )
    return localized_text(
        None, 'integration.native_cleanup.rollback_pending',
        '组件部署未完成，已保留现场和已有备份；后台不会清理现场。',
    )


def native_directory_busy_detail() -> str:
    return localized_text(
        None, 'integration.native_cleanup.directory_busy',
        '未取得组件目录的独占权限，未更改组件文件。',
    )
