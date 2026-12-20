# 使用临时偏好与逻辑屏幕矩形验证窗口恢复，不接触实际配置。
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QRect, QSize, Qt
from PySide6.QtWidgets import QApplication, QMainWindow

from src.integrations.preferences.json_store import LocalPreferencesStore
from src.ui.main_window.window_state import WindowStateController, restored_bounds

NTE_TEST_TIER = "core"


@pytest.mark.parametrize("pixels,scale", [((1280, 720), 1), ((1920, 1080), 1.25),
                                           ((2560, 1440), 1.5), ((3840, 2160), 2)])
def test_changed_work_area_and_unplugged_secondary(pixels, scale):
    work = QRect(-int(pixels[0] / scale), 30, int(pixels[0] / scale), int(pixels[1] / scale) - 60)
    primary = QRect(0, 0, 1280, 680)
    state = dict(screen="left", maximized=True, area=[-2000, 0, 2000, 1200], normal=[-1450, 200, 1300, 940])
    minimum = QSize(1000, 700)
    index, rect, maximized = restored_bounds(state, [("main", primary), ("left", work)], minimum)
    assert index == 1 and maximized and work.contains(rect)
    assert rect.size() == QSize(1300, 940).boundedTo(work.size())
    index, rect, _ = restored_bounds(state, [("main", primary)], minimum)
    assert index == 0 and rect == primary
    assert restored_bounds(dict(state, normal=[0, 0, -1, 20]), [("main", primary)], minimum) is None
    assert restored_bounds(dict(state, maximized="false"), [("main", primary)], minimum) is None


def test_resize_restart_minimize_maximize_and_preferences(tmp_path):
    app = QApplication.instance() or QApplication([])
    store = LocalPreferencesStore(tmp_path / "prefs.json")
    store.update({"locale": "ko-KR"})
    windows = []
    try:
        for step in range(3):
            w = QMainWindow()
            windows.append(w)
            w.setWindowFlags(Qt.FramelessWindowHint)
            state = WindowStateController(w, store)
            w.show()
            app.processEvents()
            if step == 0:
                for width in range(300, 400):
                    w.resize(width, 250)
                w.move(40, 50)
                app.processEvents()
                assert store.read() == {"locale": "ko-KR"}
                assert state.timer.isActive()
                w.showMinimized()
            elif step == 1:
                assert w.geometry() == QRect(40, 50, 399, 250)
                w.showMaximized()
            else:
                assert w.isMaximized()
                w.showNormal()
                app.processEvents()
                assert w.geometry() == QRect(40, 50, 399, 250)
            app.processEvents()
            state.close()
            w.hide()
            assert store.read()["locale"] == "ko-KR"
    finally:
        for w in windows:
            w.close()
            w.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_corrupt_preferences_are_not_overwritten(tmp_path):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "prefs.json"
    path.write_bytes(b"{")
    w = QMainWindow()
    controller = WindowStateController(w, LocalPreferencesStore(path))
    try:
        w.show()
        app.processEvents()
        controller.close()
        assert path.read_bytes() == b"{"
    finally:
        w.close()
        w.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
