# 为无边框主窗口提供全边缘与四角鼠标拖拽缩放及光标提示。
"""Application-level edge resize filter for the frameless main window."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget


_EdgeFlags = tuple[bool, bool, bool, bool]


class FramelessEdgeResizeController(QObject):
    """在子控件铺满无边框主窗口时接管边缘悬停与拖拽缩放。"""

    def __init__(self, window: QWidget, *, margin: int = 6) -> None:
        super().__init__(window)
        self._window = window
        self._margin = max(4, int(margin))
        self._active_edges: _EdgeFlags | None = None
        self._start_global_pos: QPoint | None = None
        self._start_geometry: QRect | None = None
        self._cursor_shape: Qt.CursorShape | None = None
        self._installed = False
        window.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._installed = True
        window.destroyed.connect(self.detach)

    def detach(self) -> None:
        self._end_resize()
        self._set_resize_cursor(None)
        if self._installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._installed = False

    def edges_at(self, local_pos: QPoint) -> _EdgeFlags:
        w, h = self._window.width(), self._window.height()
        if w <= 0 or h <= 0:
            return (False, False, False, False)
        x, y = local_pos.x(), local_pos.y()
        if x < 0 or y < 0 or x >= w or y >= h:
            return (False, False, False, False)
        m = self._margin
        return (x < m, y < m, x >= w - m, y >= h - m)

    @staticmethod
    def cursor_for_edges(edges: _EdgeFlags) -> Qt.CursorShape | None:
        left, top, right, bottom = edges
        if (left and top) or (right and bottom):
            return Qt.CursorShape.SizeFDiagCursor
        if (left and bottom) or (right and top):
            return Qt.CursorShape.SizeBDiagCursor
        if left or right:
            return Qt.CursorShape.SizeHorCursor
        if top or bottom:
            return Qt.CursorShape.SizeVerCursor
        return None

    def _can_resize(self) -> bool:
        window = self._window
        if not window.isVisible() or window.isMaximized() or window.isFullScreen():
            return False
        if QApplication.activeModalWidget() is not None:
            return False
        if QApplication.activePopupWidget() is not None:
            return False
        return True

    def _set_resize_cursor(self, shape: Qt.CursorShape | None) -> None:
        if shape is None:
            if self._cursor_shape is not None:
                QApplication.restoreOverrideCursor()
                self._cursor_shape = None
            return
        if self._cursor_shape is None:
            QApplication.setOverrideCursor(QCursor(shape))
        elif self._cursor_shape != shape:
            QApplication.changeOverrideCursor(QCursor(shape))
        self._cursor_shape = shape

    def _end_resize(self) -> None:
        if QWidget.mouseGrabber() is self._window:
            self._window.releaseMouse()
        self._active_edges = None
        self._start_global_pos = None
        self._start_geometry = None

    def _apply_resize(self, global_pos: QPoint) -> None:
        if self._active_edges is None or self._start_global_pos is None or self._start_geometry is None:
            return
        dx = global_pos.x() - self._start_global_pos.x()
        dy = global_pos.y() - self._start_global_pos.y()
        start = self._start_geometry
        geo = QRect(start)
        min_w = max(1, self._window.minimumWidth())
        min_h = max(1, self._window.minimumHeight())
        max_w = max(min_w, self._window.maximumWidth())
        max_h = max(min_h, self._window.maximumHeight())
        left, top, right, bottom = self._active_edges
        if left:
            new_left = start.left() + dx
            new_left = min(new_left, start.right() - min_w + 1)
            new_left = max(new_left, start.right() - max_w + 1)
            geo.setLeft(new_left)
        if right:
            new_right = start.right() + dx
            new_right = max(new_right, start.left() + min_w - 1)
            new_right = min(new_right, start.left() + max_w - 1)
            geo.setRight(new_right)
        if top:
            new_top = start.top() + dy
            new_top = min(new_top, start.bottom() - min_h + 1)
            new_top = max(new_top, start.bottom() - max_h + 1)
            geo.setTop(new_top)
        if bottom:
            new_bottom = start.bottom() + dy
            new_bottom = max(new_bottom, start.top() + min_h - 1)
            new_bottom = min(new_bottom, start.top() + max_h - 1)
            geo.setBottom(new_bottom)
        if geo != self._window.geometry():
            self._window.setGeometry(geo)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(watched, QWidget):
            return False
        if watched.window() is not self._window:
            if self._active_edges is None and self._cursor_shape is not None and event.type() == QEvent.Type.HoverMove:
                self._set_resize_cursor(None)
            return False

        event_type = event.type()
        if self._active_edges is not None:
            if event_type == QEvent.Type.MouseMove:
                if not (event.buttons() & Qt.MouseButton.LeftButton):
                    self._end_resize()
                    self._set_resize_cursor(None)
                    return False
                self._apply_resize(event.globalPosition().toPoint())
                return True
            if event_type == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                self._end_resize()
                local = self._window.mapFromGlobal(event.globalPosition().toPoint())
                self._set_resize_cursor(self.cursor_for_edges(self.edges_at(local)) if self._can_resize() else None)
                return True
            if event_type in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide, QEvent.Type.Close):
                self._end_resize()
                self._set_resize_cursor(None)
            return False

        if not self._can_resize():
            if self._cursor_shape is not None:
                self._set_resize_cursor(None)
            return False

        if event_type in (QEvent.Type.HoverMove, QEvent.Type.MouseMove):
            if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
                self._set_resize_cursor(None)
                return False
            local = self._window.mapFromGlobal(QCursor.pos())
            self._set_resize_cursor(self.cursor_for_edges(self.edges_at(local)))
            return False

        if event_type in (QEvent.Type.Leave, QEvent.Type.HoverLeave) and watched is self._window:
            self._set_resize_cursor(None)
            return False

        if event_type == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            global_pos = event.globalPosition().toPoint()
            edges = self.edges_at(self._window.mapFromGlobal(global_pos))
            if any(edges):
                self._active_edges = edges
                self._start_global_pos = global_pos
                self._start_geometry = QRect(self._window.geometry())
                self._set_resize_cursor(self.cursor_for_edges(edges))
                # 抓捕鼠标保证向外拖拽超出当前边框时仍连续收到移动事件。
                self._window.grabMouse()
                return True

        return False
