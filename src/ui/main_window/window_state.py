# 主窗口仅记录 Qt 逻辑坐标；按显示器工作区恢复，不随账号切换。
from PySide6.QtCore import QEvent, QObject, QRect, QTimer, Qt
from PySide6.QtGui import QGuiApplication

from src.integrations.preferences.json_store import LocalPreferencesStore
from src.utils.logger import logger


_KEY = "main_window_v1"


def restored_bounds(state, screens, minimum):
    """主屏排首位。显示器断开时居中；位置按可移动余量计算，避免重复套用 DPI。"""
    if not isinstance(state, dict) or not screens:
        return None
    name, maximized = state.get("screen"), state.get("maximized")
    if not isinstance(name, str) or type(maximized) is not bool:
        return None
    for key in ("area", "normal"):
        values = state.get(key)
        if not isinstance(values, list) or len(values) != 4:
            return None
        if any(type(v) is not int or abs(v) > 1_000_000 for v in values) or min(values[2:]) <= 0:
            return None
    old, normal = QRect(*state["area"]), QRect(*state["normal"])
    matches = [i for i, (label, _) in enumerate(screens) if label == name]
    index = next((i for i in matches if screens[i][1] == old), matches[0] if matches else 0)
    area = screens[index][1]
    if not area.isValid():
        return None

    def axis(start, span, pos, length, origin, space, limit):
        size = min(space, max(limit, length))
        ratio = (pos - start) / (span - length) if matches and span > length else 0.5
        return origin + round(max(0, min(1, ratio)) * (space - size)), size

    x, width = axis(old.x(), old.width(), normal.x(), normal.width(),
                    area.x(), area.width(), minimum.width())
    y, height = axis(old.y(), old.height(), normal.y(), normal.height(),
                     area.y(), area.height(), minimum.height())
    return index, QRect(x, y, width, height), maximized


class WindowStateController(QObject):
    def __init__(self, window, store: LocalPreferencesStore):
        super().__init__(window)
        self.window = window
        self.store = store
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.flush)
        self.pending = None
        self.saved = None
        try:
            self.saved = (store.read() or {}).get(_KEY)
        except (OSError, ValueError):
            logger.warning("window_state_read_failed")
        screens = QGuiApplication.screens()
        restored = restored_bounds(self.saved, [(s.name(), s.availableGeometry()) for s in screens],
                                   window.minimumSize())
        if restored:
            index, rect, maximized = restored
            screen = screens[index]
            window.setMinimumSize(window.minimumSize().boundedTo(screen.availableGeometry().size()))
            window.setScreen(screen)
            window.setGeometry(rect)
            if maximized:
                window.setWindowState(Qt.WindowMaximized)
        window.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Show, QEvent.Move, QEvent.Resize, QEvent.WindowStateChange):
            if obj.isVisible() and not obj.isMinimized() and not obj.isFullScreen():
                maximized = obj.isMaximized()
                rect = obj.normalGeometry() if maximized else obj.geometry()
                screen = obj.screen() if maximized else QGuiApplication.screenAt(rect.center()) or obj.screen()
                if rect.isValid() and screen:
                    self.pending = dict(screen=screen.name(), area=list(screen.availableGeometry().getRect()),
                                        normal=list(rect.getRect()), maximized=maximized)
                    self.timer.start(450)
        return False

    def flush(self):
        self.timer.stop()
        if self.pending is None or self.pending == self.saved:
            return
        try:
            self.store.update({_KEY: self.pending})
            self.saved = self.pending
        except (OSError, ValueError):
            logger.warning("window_state_save_failed")

    def close(self):
        self.window.removeEventFilter(self)
        self.flush()
