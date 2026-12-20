# 无边框主窗口标题栏矢量控制按钮（最小化 / 最大化与还原 / 关闭），替代字体字符以统一视觉比例并适配三主题。
"""Vector-painted window caption controls for the frameless title bar."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QPushButton

from src.app.theme import theme_color


class TitleBarControlButton(QPushButton):
    """自绘矢量标题栏窗口控制按钮，解决不同字体下 `□` 偏小错位的问题。"""

    def __init__(self, kind: str, parent=None) -> None:
        super().__init__("", parent)
        self._kind = kind
        if kind == "close":
            self.setObjectName("btnClose")
        elif kind == "maximize":
            self.setObjectName("btnMaximize")
        else:
            self.setObjectName("btnMinimize")
        self.setFixedSize(36, 28)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _icon_color(self) -> QColor:
        if self.underMouse():
            if self._kind == "close":
                return QColor("#ffffff")
            return QColor(theme_color("#c9d1d9"))
        return QColor(theme_color("#8b949e"))

    def _is_window_maximized(self) -> bool:
        win = self.window()
        return bool(win is not None and win.isMaximized())

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        # 先交由 QSS 绘制悬停背景与圆角（含关闭按钮的红色悬停底色），再叠加统一尺寸的矢量图标。
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(
            self._icon_color(),
            1.45,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = self.width() / 2.0
        cy = self.height() / 2.0

        if self._kind == "minimize":
            painter.drawLine(QPointF(cx - 5.0, cy), QPointF(cx + 5.0, cy))
        elif self._kind == "maximize":
            if self._is_window_maximized():
                # 还原双窗重叠图标，整体外框仍严格落在 10x10 视觉区域内。
                front = QRectF(cx - 5.0, cy - 2.6, 7.6, 7.6)
                painter.drawRoundedRect(front, 1.2, 1.2)
                back = QPainterPath()
                back.moveTo(cx - 2.6, cy - 2.6)
                back.lineTo(cx - 2.6, cy - 3.8)
                back.quadTo(cx - 2.6, cy - 5.0, cx - 1.4, cy - 5.0)
                back.lineTo(cx + 3.8, cy - 5.0)
                back.quadTo(cx + 5.0, cy - 5.0, cx + 5.0, cy - 3.8)
                back.lineTo(cx + 5.0, cy + 1.4)
                back.quadTo(cx + 5.0, cy + 2.6, cx + 3.8, cy + 2.6)
                back.lineTo(cx + 2.6, cy + 2.6)
                painter.drawPath(back)
            else:
                painter.drawRoundedRect(QRectF(cx - 5.0, cy - 5.0, 10.0, 10.0), 1.4, 1.4)
        else:
            painter.drawLine(QPointF(cx - 4.6, cy - 4.6), QPointF(cx + 4.6, cy + 4.6))
            painter.drawLine(QPointF(cx + 4.6, cy - 4.6), QPointF(cx - 4.6, cy + 4.6))

        painter.end()
