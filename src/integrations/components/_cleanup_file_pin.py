# 在清理期间固定同一文件对象，不把哈希核对结果转移给后来出现的同名文件。
from contextlib import contextmanager
from hashlib import file_digest
import os
from pathlib import Path
import stat


_REPARSE_POINT = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)


def _open_windows(path: Path):
    import ctypes as C
    from ctypes import wintypes as W
    import msvcrt

    kernel = C.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = (
        W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE,
    )
    kernel.CreateFileW.restype = W.HANDLE
    kernel.CloseHandle.argtypes = (W.HANDLE,)
    kernel.CloseHandle.restype = W.BOOL
    kernel.SetFileInformationByHandle.argtypes = (W.HANDLE, C.c_int, C.c_void_p, W.DWORD)
    kernel.SetFileInformationByHandle.restype = W.BOOL
    # GENERIC_READ | DELETE、无共享、OPEN_EXISTING、打开重解析点本身。
    handle = kernel.CreateFileW(str(path), 0x80010000, 0, None, 3, 0x00200000, None)
    if handle == C.c_void_p(-1).value:
        raise C.WinError(C.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(handle)
        raise

    def mark_delete():
        # FileDispositionInfo: BOOLEAN；只在核验通过后标记当前句柄，而非再次按路径删除。
        delete_file = C.c_ubyte(1)
        if not kernel.SetFileInformationByHandle(handle, 4, C.byref(delete_file), C.sizeof(delete_file)):
            raise C.WinError(C.get_last_error())

    return fd, mark_delete


def _plain_file(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & _REPARSE_POINT


@contextmanager
def pin_cleanup_target(path: Path):
    """持有普通文件直到复核和删除；仅接受本次文件对象，不接受同名替换。"""
    try:
        if os.name == 'nt':
            fd, mark_delete = _open_windows(path)
        else:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            mark_delete = path.unlink
    except FileNotFoundError:
        yield None
        return
    with os.fdopen(fd, 'rb') as stream:
        pinned = os.fstat(stream.fileno())
        if not _plain_file(pinned):
            yield '', lambda: False
            return
        digest = file_digest(stream, 'sha256').hexdigest()

        def remove() -> bool:
            try:
                current = path.lstat()
            except FileNotFoundError:
                return False
            if (not _plain_file(current) or not os.path.samestat(pinned, current)
                    or (current.st_size, current.st_mtime_ns, current.st_ctime_ns)
                    != (pinned.st_size, pinned.st_mtime_ns, pinned.st_ctime_ns)):
                return False
            mark_delete()  # Windows 在关闭同一句柄时提交删除。
            return True

        yield digest, remove
