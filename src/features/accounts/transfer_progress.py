# 账号传输后台执行文件事务，替换前在界面线程确认原账号已释放。
from concurrent.futures import Future

from PySide6.QtCore import QEventLoop, QThread, Qt, Signal, Slot
from PySide6.QtWidgets import QDialog, QProgressBar, QVBoxLayout

from src.app.window_geometry import fit_dialog_to_available_screen
from src.ui.common.text_catalog import plain_label


class _TransferThread(QThread):
    release_requested = Signal(str)

    def __init__(self, parent, operation):
        super().__init__(parent)
        self.operation = operation
        self.outcome = Future()
        self.released = Future()

    def _before_replace(self, account_id):
        # 服务在索引锁外调用；只有原账号任务已停止才能继续替换目录。
        self.release_requested.emit(account_id)
        self.released.result()

    def run(self):
        try:
            result = self.operation(self._before_replace)
        except BaseException as exc:
            # 保留目录占用、恢复失败等异常类型，沿用原来的回切分支。
            self.outcome.set_exception(exc)
        else:
            self.outcome.set_result(result)


class AccountTransferProgress(QDialog):
    def __init__(self, parent, title, message, *, release=None):
        super().__init__(parent)
        self._release = release
        self._worker = None
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        layout = QVBoxLayout(self)
        label = plain_label(message, self)
        label.setWordWrap(True)
        layout.addWidget(label)
        progress = QProgressBar(self)
        progress.setRange(0, 0)
        layout.addWidget(progress)
        self.resize(380, 110)
        fit_dialog_to_available_screen(self)

    def reject(self):
        if self._worker is None:
            super().reject()

    def closeEvent(self, event):
        if self._worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)

    @Slot(str)
    def _release_owner(self, account_id):
        if self._worker is None or not self._worker.released.set_running_or_notify_cancel():
            return
        try:
            self._release(account_id)
        except BaseException as exc:
            self._worker.released.set_exception(exc)
        else:
            self._worker.released.set_result(None)

    def run(self, operation):
        loop = QEventLoop(self)
        worker = self._worker = _TransferThread(self, operation)
        worker.release_requested.connect(self._release_owner, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(loop.quit, Qt.ConnectionType.QueuedConnection)
        self.show()
        worker.start()
        try:
            loop.exec()
        finally:
            # 应用退出导致事件循环提前结束时，不让后台一直等待尚未执行的界面回调。
            worker.released.cancel()
            worker.wait()
            self._worker = None
            self.hide()
            self.deleteLater()
        return worker.outcome.result()
