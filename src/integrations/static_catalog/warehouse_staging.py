# 为三条仓库计算路径管理本机独占副本，任务结束关闭 pin 后才清理。
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
from tempfile import mkdtemp
from threading import Lock
from time import monotonic, sleep

from src.integrations.static_catalog._static_release_pin import (
    WindowsStaticFilePin, _check_path_member, _is_fixed_drive, _reject_reparse_path,
)
from src.integrations.static_catalog.static_catalog_release import StaticCatalogReleaseError, _reject_sidecars
from src.observability import OperationContext, log_event
from src.observability.stage_timings import timed_call


class WarehouseStagingError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__({
            "workspace_unavailable": "仓库计算暂存目录不可用，请检查本机存储空间和权限后重试。",
            "workspace_cleanup": "仓库计算暂存目录清理失败，请完全退出计算器后重试。",
            "static_sharing": "仓库计算所需的静态文件正在被占用，请稍后重试。",
            "static_path": "仓库计算所需的静态文件路径不受支持，请检查安装位置。",
            "static_read": "仓库计算的静态文件读取失败，请查看日志中的失败阶段。",
            "workspace_copy": "仓库计算输入的暂存失败，请检查本机存储空间和权限后重试。",
        }[code])


def _report(stage: str, code: str, error: BaseException | None = None, candidate: str | None = None) -> None:
    # 不记录异常正文、任务目录拼写或源路径；区分候选位置仅记录稳定类别。
    try:
        log_event(
            "WARNING", "warehouse.staging_failed", "仓库计算暂存阶段失败",  # ui-text: internal
            OperationContext.create("warehouse"), phase="failed", stage=stage, code=code,
            candidate=candidate, winerror=getattr(error, "winerror", None),
            errno=getattr(error, "errno", None), sqlite_errorcode=getattr(error, "sqlite_errorcode", None),
        )
    except Exception:
        pass  # 诊断失败不遮蔽原始错误。


def _read_error(error: OSError) -> str:
    code = getattr(error, "winerror", None)
    if code in (32, 33):
        return "static_sharing"
    if code in (1, 50):
        return "static_path"
    return "static_read"


@dataclass(frozen=True, slots=True)
class StagedWarehouseInputs:
    root: Path
    source_name: str
    identity: tuple[int, int]

    @property
    def static(self) -> Path:
        return self.root / "data" / self.source_name

    @property
    def config(self) -> Path:
        return self.root / "config"

    @property
    def manifest(self) -> Path:
        return self.static.with_name("manifest.json")

    @property
    def stats(self) -> Path:
        return self.config / "stats.json"

    @property
    def probe(self) -> Path:
        return self.root / ".probe"

    def cleanup(self) -> None:
        # 只清理本任务创建的固定成员。对意外内容或路径重定向停止清理，不递归。
        # 祖先只遍历一次，两个子目录再逐个核对，不向任何未确认的目录写入或递归清理。
        info = _reject_reparse_path(self.root, allow_missing=True)
        if info is None:
            return
        if _identity(info) != self.identity:
            raise OSError("warehouse task directory identity changed")
        for folder in (self.static.parent, self.config):
            _check_path_member(folder, allow_missing=True)
        for path in (self.probe, self.stats, self.manifest, self.static):
            path.unlink(missing_ok=True)
        for folder in (self.config, self.static.parent, self.root):
            try:
                folder.rmdir()
            except FileNotFoundError:
                pass


class WarehouseStaging:
    """只缓存探测过的位置和目录身份；每个任务独占副本，不跨账号复用资料。"""

    def __init__(self, locations: tuple[tuple[str, Path], ...]) -> None:
        self._locations = locations
        self._checked: dict[Path, tuple[int, int]] = {}
        self._preferred: Path | None = None
        self._lock = Lock()

    @classmethod
    def for_application(cls, data_root: Path, local_appdata: Path | None) -> "WarehouseStaging":
        locations = [("app_data", Path(data_root) / "cache" / "warehouse-staging")]
        if local_appdata is not None:
            fallback = Path(local_appdata) / "NTE Drive Calc" / "cache" / "warehouse-staging"
            if fallback != locations[0][1]:
                locations.append(("local_appdata", fallback))
        return cls(tuple(locations))

    def _allocate(self, source_name: str, checkpoint: Callable[[], None]) -> StagedWarehouseInputs:
        last_error = None
        with self._lock:
            ordered = sorted(self._locations, key=lambda location: location[1] != self._preferred)
            for kind, parent in ordered:
                checkpoint()
                workspace = None
                try:
                    if not parent.is_absolute() or not _is_fixed_drive(parent):
                        raise OSError("warehouse staging is not on a local fixed volume")
                    info = _reject_reparse_path(parent, allow_missing=True)
                    if info is None:
                        parent.mkdir(parents=True, exist_ok=True)
                        info = _reject_reparse_path(parent)
                    if info is None or not stat.S_ISDIR(info.st_mode):
                        raise OSError("warehouse staging location is not a directory")
                    identity = _identity(info)
                    root = Path(mkdtemp(dir=parent, prefix="task-"))
                    root_info = _check_path_member(root)
                    if root_info is None or not stat.S_ISDIR(root_info.st_mode):
                        raise OSError("warehouse task directory disappeared")
                    workspace = StagedWarehouseInputs(root, source_name, _identity(root_info))
                    if not identity[1] or self._checked.get(parent) != identity:
                        with workspace.probe.open("xb") as destination:
                            destination.write(b"nte")
                        with WindowsStaticFilePin(workspace.probe):
                            pass
                        workspace.probe.unlink()
                        self._checked[parent] = identity
                    workspace.static.parent.mkdir()
                    workspace.config.mkdir()
                    self._preferred = parent
                    return workspace
                except OSError as error:
                    last_error = error
                    self._checked.pop(parent, None)
                    _report("prepare", "workspace_unavailable", error, kind)
                    if workspace is not None:
                        _cleanup(workspace, propagate=False)
        raise WarehouseStagingError("workspace_unavailable") from last_error

    @contextmanager
    def freeze(self, source: Path, stats: Path, *, cancel_check: Callable[[], bool],
               timings=None, phase: str = "input", check_context: Callable[[], None] | None = None) -> Iterator[StagedWarehouseInputs]:
        def checkpoint():
            if cancel_check():
                raise CancelledError()

        workspace = timed_call(timings, f"{phase}.staging_prepare", self._allocate, source.name, checkpoint)
        succeeded = False
        try:
            checkpoint()
            expected_manifest = timed_call(
                timings, f"{phase}.static_copy", _copy_release, source, workspace, checkpoint, check_context,
            )
            if timings is not None:
                try:
                    timings.note(f"{phase}.static_copy", copied_bytes=workspace.static.stat().st_size +
                                 workspace.manifest.stat().st_size)
                except OSError:
                    pass  # 计时字段不参与数据有效性判定。
            checkpoint()
            try:
                expected_stats = timed_call(timings, f"{phase}.config_copy", _copy_stats, stats, workspace.stats)
            except OSError as error:
                _report("config_copy", "workspace_copy", error)
                raise WarehouseStagingError("workspace_copy") from error
            checkpoint()
            # 专属副本跨后续 SQLite / 分析子进程重新打开仍拒绝写入或替换。
            with _read_pin(workspace.manifest, "staged_open") as manifest, \
                    _read_pin(workspace.static, "staged_open"), \
                    _read_pin(workspace.stats, "staged_open") as stats_pin:
                if manifest.sha256()[0] != expected_manifest:
                    _report("staged_verify", "release_changed")
                    raise StaticCatalogReleaseError(
                        "仓库计算的静态发行清单在暂存期间变化，请重试。", code="release_changed",
                    )
                if stats_pin.sha256()[0] != expected_stats:
                    _report("staged_verify", "workspace_copy")
                    raise WarehouseStagingError("workspace_copy")
                try:
                    yield workspace
                except StaticCatalogReleaseError as error:
                    if error.code != "release_waiting":
                        raise
                    cause = error.__cause__
                    code = _read_error(cause) if isinstance(cause, OSError) else "static_read"
                    _report("staged_read", code, cause or error)
                    raise WarehouseStagingError(code) from error
            succeeded = True
        finally:
            timed_call(timings, f"{phase}.staging_cleanup", _cleanup, workspace, propagate=succeeded)


def warehouse_staging(config_dir: Path, owner: WarehouseStaging | None) -> WarehouseStaging:
    # 离线工具/直接服务调用同样显式以应用配置的同级目录作为可丢弃区。
    return owner if owner is not None else WarehouseStaging.for_application(config_dir.absolute().parent, None)


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _copy_stats(source: Path, destination: Path) -> str:
    digest = hashlib.sha256()
    with source.open("rb") as src, destination.open("xb") as dst:
        for block in iter(lambda: src.read(64 * 1024), b""):
            digest.update(block)
            dst.write(block)
    return digest.hexdigest()


@contextmanager
def _read_pin(path: Path, stage: str) -> Iterator[WindowsStaticFilePin]:
    try:
        pin = WindowsStaticFilePin(path)
    except OSError as error:
        code = _read_error(error)
        _report(stage, code, error)
        raise WarehouseStagingError(code) from error
    with pin:
        yield pin


def _wait_for_source(delay: float, checkpoint: Callable[[], None]) -> None:
    deadline = monotonic() + delay
    while True:
        checkpoint()
        remaining = deadline - monotonic()
        if remaining <= 0:
            return
        sleep(min(remaining, 0.025))


@contextmanager
def _source_pins(source: Path, checkpoint: Callable[[], None], check_context: Callable[[], None] | None):
    # 两个源文件共用一次退避预算。退出 ExitStack 后才等待，不持清单阻塞发行替换。
    delays = iter((0.05, 0.1, 0.2, 0.4, 0.8))
    while True:
        checkpoint()
        _reject_sidecars(source)
        with ExitStack() as pins:
            try:
                stage = "source_manifest_open"
                manifest = pins.enter_context(WindowsStaticFilePin(source.with_name("manifest.json")))
                stage = "source_database_open"
                database = pins.enter_context(WindowsStaticFilePin(source))
            except OSError as error:
                code = _read_error(error)
                delay = next(delays, None) if code == "static_sharing" else None
                if delay is None:
                    _report(stage, code, error)
                    raise WarehouseStagingError(code) from error
            else:
                # 复制开始后任何错误都原样向外传递，不重放部分复制或业务计算。
                yield manifest, database
                return
        _wait_for_source(delay, checkpoint)
        if check_context is not None:
            check_context()


def _copy_release(source: Path, workspace: StagedWarehouseInputs, checkpoint: Callable[[], None],
                  check_context: Callable[[], None] | None = None) -> str:
    with _source_pins(source, checkpoint, check_context) as (manifest, database):
        _reject_sidecars(database.path)
        try:
            identity = manifest.sha256()[0]
            manifest.copy_to(workspace.manifest, checkpoint)
            database.copy_to(workspace.static, checkpoint)
        except OSError as error:
            code = "static_sharing" if _read_error(error) == "static_sharing" else "workspace_copy"
            _report("release_copy", code, error)
            raise WarehouseStagingError(code) from error
        _reject_sidecars(database.path)
        return identity


def _cleanup(workspace: StagedWarehouseInputs, *, propagate: bool) -> None:
    try:
        workspace.cleanup()
    except OSError as error:
        _report("cleanup", "workspace_cleanup", error)
        if propagate:
            raise WarehouseStagingError("workspace_cleanup") from error
