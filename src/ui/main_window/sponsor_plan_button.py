# 顶部标题栏右侧「赞助计划」胶囊按钮，测试版期间自动切换为 116px 窄框平滑滚动播报。
"""Compact title-bar sponsor plan pill button with hover-pausing beta marquee."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QPushButton

from src.app.theme import current_theme_name, theme_color
from src.ui.common.text_catalog import plain_tooltip, resolve_text_catalog


class SponsorPlanButton(QPushButton):
    """平时静默显示「赞助计划」，测试版期间自动滚动「测试版已发布，赞助可抢先体验」。"""

    IDLE_WIDTH = 84
    BETA_WIDTH = 116
    PILL_HEIGHT = 24
    _TICK_MS = 33
    _SPEED_PX_PER_TICK = 1.0  # 约 30 px/s，在 116px 窄框内平滑易读。
    _MARQUEE_GAP = 32

    def __init__(self, parent=None, *, text_catalog=None) -> None:
        super().__init__(parent)
        self.text_catalog = resolve_text_catalog(text_catalog)
        self.setObjectName("titleBarSponsorPlanButton")
        self.setFixedHeight(self.PILL_HEIGHT)
        self.setFixedWidth(self.IDLE_WIDTH)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._beta_active = False
        self._hovered = False
        self._scroll_offset = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._advance)
        self._sync_metadata()

    @property
    def beta_active(self) -> bool:
        return self._beta_active

    def _idle_text(self) -> str:
        return self.text_catalog.render("navigation.titlebar.sponsor_plan")

    def _beta_text(self) -> str:
        return self.text_catalog.render("navigation.titlebar.sponsor_beta_marquee")

    def _sync_metadata(self) -> None:
        label = self._beta_text() if self._beta_active else self._idle_text()
        self.setAccessibleName(label)
        self.setToolTip(plain_tooltip(label))

    def set_beta_available(self, available: bool) -> None:
        flag = bool(available)
        if flag == self._beta_active:
            return
        self._beta_active = flag
        self._scroll_offset = 0.0
        self.setFixedWidth(self.BETA_WIDTH if flag else self.IDLE_WIDTH)
        self._sync_metadata()
        self._sync_timer()
        self.update()

    def _sync_timer(self) -> None:
        should_run = self._beta_active and not self._hovered and self.isVisible()
        if should_run:
            if not self._timer.isActive():
                self._timer.start()
        elif self._timer.isActive():
            self._timer.stop()

    def _font(self) -> QFont:
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold if self._beta_active else QFont.Weight.Medium)
        return font

    def _advance(self) -> None:
        if not self._beta_active or self._hovered or not self.isVisible():
            self._timer.stop()
            return
        text_width = self.fontMetrics().horizontalAdvance(self._beta_text())
        # 使用当前绘制字体计算周期，避免不同 DPI 下回绕跳变。
        from PySide6.QtGui import QFontMetrics
        cycle = max(1, QFontMetrics(self._font()).horizontalAdvance(self._beta_text()) + self._MARQUEE_GAP)
        if text_width <= 0:
            return
        self._scroll_offset = (self._scroll_offset + self._SPEED_PX_PER_TICK) % cycle
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._sync_timer()
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._sync_timer()
        self.update()
        super().leaveEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_timer()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_timer()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        is_light = current_theme_name() == "light"

        if self._beta_active:
            if is_light:
                bg = QColor("#d8f5df" if self._hovered else "#e8f8ec")
            else:
                bg = QColor(35, 134, 54, 72 if self._hovered else 42)
            border = QColor(theme_color("#3fb950" if self._hovered else "#2ea043"))
            fg = QColor(theme_color("#3fb950"))
            dot = QColor(theme_color("#3fb950"))
        else:
            bg = QColor(theme_color("#30363d" if self._hovered else "#21262d"))
            border = QColor(theme_color("#484f58" if self._hovered else "#30363d"))
            fg = QColor(theme_color("#f0f6fc" if self._hovered else "#c9d1d9"))
            dot = QColor(theme_color("#3fb950"))

        painter.setBrush(bg)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(rect, 11, 11)

        font = self._font()
        painter.setFont(font)

        if not self._beta_active:
            text = self._idle_text()
            fm = painter.fontMetrics()
            text_w = fm.horizontalAdvance(text)
            total_w = 6 + 5 + text_w
            start_x = rect.center().x() - total_w // 2
            painter.setBrush(dot)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(start_x, rect.center().y() - 3, 6, 6)
            painter.setPen(fg)
            painter.drawText(
                QRect(start_x + 11, rect.top(), text_w + 2, rect.height()),
                Qt.AlignmentFlag.AlignVCenter,
                text,
            )
            painter.end()
            return

        dot_x = rect.left() + 9
        painter.setBrush(dot)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(dot_x, rect.center().y() - 3, 6, 6)

        clip = QRect(dot_x + 10, rect.top() + 1, rect.right() - (dot_x + 10) - 8, rect.height() - 2)
        if clip.width() > 2 and clip.height() > 2:
            dpr = max(1.0, float(self.devicePixelRatioF()))
            layer = QImage(
                max(1, int(round(clip.width() * dpr))),
                max(1, int(round(clip.height() * dpr))),
                QImage.Format.Format_ARGB32_Premultiplied,
            )
            layer.setDevicePixelRatio(dpr)
            layer.fill(Qt.GlobalColor.transparent)
            lp = QPainter(layer)
            lp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            lp.setFont(font)
            lp.setPen(fg)
            text = self._beta_text()
            tw = lp.fontMetrics().horizontalAdvance(text)
            x = -int(round(self._scroll_offset))
            lp.drawText(QRect(x, 0, tw + 4, clip.height()), Qt.AlignmentFlag.AlignVCenter, text)
            lp.drawText(
                QRect(x + tw + self._MARQUEE_GAP, 0, tw + 4, clip.height()),
                Qt.AlignmentFlag.AlignVCenter,
                text,
            )
            fade = min(12.0, clip.width() / 4.0)
            ratio = fade / max(1.0, float(clip.width()))
            grad = QLinearGradient(0.0, 0.0, float(clip.width()), 0.0)
            grad.setColorAt(0.0, QColor(0, 0, 0, 0))
            grad.setColorAt(ratio, QColor(0, 0, 0, 255))
            grad.setColorAt(1.0 - ratio, QColor(0, 0, 0, 255))
            grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            lp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            lp.fillRect(0, 0, clip.width(), clip.height(), grad)
            lp.end()
            painter.drawImage(clip.topLeft(), layer)
        painter.end()
