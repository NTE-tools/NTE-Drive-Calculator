# 验证账号导入导出的界面响应、线程归属和真实临时账号往返。
from threading import Event, get_ident

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QPushButton, QWidget

from src.features.accounts import manager as module
from tests.accounts.test_account_import_directory_busy import _manager
from tests.support.auto_sync_ui_fixture import application, dispose


@pytest.mark.parametrize("importing", [False, True])
def test_transfer_keeps_gui_responsive_and_switches_on_gui(tmp_path, monkeypatch, importing):
    app = application()
    manager = _manager(tmp_path)
    archive = tmp_path / "sample.zip"
    if importing:
        module.export_account_data(manager, "A", archive)
    parent = QWidget()
    gui = get_ident()
    workers, ticks, switches, messages = [], [], [], []
    pulse = Event()
    action = "import_account_data" if importing else "export_account_data"
    transfer = getattr(module, action)

    def slow_transfer(*args, **kwargs):
        workers.append(get_ident())
        ticks.append(pulse.wait(1.5))
        return transfer(*args, **kwargs)

    def switch(account_id):
        switches.append((account_id, get_ident()))
        manager.set_active_account_id(account_id)
        return True

    def interact(dialog):
        timer = QTimer(dialog)
        timer.setInterval(10)
        timer.timeout.connect(lambda: pulse.set() if workers else None)
        timer.start()
        text = "导入数据" if importing else "导出数据"
        next(b for b in dialog.findChildren(QPushButton) if b.text() == text).click()
        timer.stop()
        app.processEvents()
        return 0

    monkeypatch.setattr(module, action, slow_transfer)
    monkeypatch.setattr(QFileDialog, "getOpenFileName" if importing else "getSaveFileName",
                        lambda *a, **kw: (str(archive), ""))
    for kind in ("critical", "warning", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args, k=kind: messages.append((k, get_ident())))
    monkeypatch.setattr(QDialog, "exec", interact)
    try:
        module.show_account_manager_dialog(parent, "", manager, "A", switch, lambda: None)
    finally:
        dispose(parent)
    assert messages == [("information", gui)]
    assert len(workers) == 1 and workers[0] != gui
    assert ticks == [True]
    assert archive.is_file()
    if importing:
        assert len(switches) == 2 and switches[-1] == ("A", gui)
        assert all(thread == gui for _, thread in switches)
    else:
        assert not switches


def test_release_failure_prevents_replacement():
    from src.features.accounts.transfer_progress import AccountTransferProgress

    app = application()
    owner = QWidget()
    gui = get_ident()
    released, installed = [], []

    def release(key):
        released.append((key, get_ident()))
        raise RuntimeError("switch refused")

    def operation(before_replace):
        before_replace("fixture")
        installed.append(True)

    try:
        progress = AccountTransferProgress(owner, "transfer", "import", release=release)
        with pytest.raises(RuntimeError, match="switch refused"):
            progress.run(operation)
        app.processEvents()
        assert released == [("fixture", gui)] and not installed
    finally:
        dispose(owner)
