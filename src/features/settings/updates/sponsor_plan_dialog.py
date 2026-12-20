# 点击标题栏「赞助计划」按钮时展示的核心权益与测试版上线提示弹窗。
"""Compact Sponsor Plan dialog opened from the title-bar pill button."""

from __future__ import annotations

from html import escape
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QVBoxLayout, QWidget

from src.app.constants import WUDUDEV_SPONSOR_URL
from src.app.theme import current_theme_name, theme_color, themed_style
from src.app.window_geometry import fit_dialog_to_available_screen
from src.ui.common.text_catalog import TextActionButton, plain_label, resolve_text_catalog


class _SponsorBenefitIcon(QWidget):
    """三主题自适应的矢量微图标（闪电 / 下载 / 群聊）。"""

    def __init__(self, kind: str, fg_dark: str, bg_tone: str, parent=None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._fg_dark = fg_dark
        self._bg_tone = bg_tone
        self.setFixedSize(32, 32)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        is_light = current_theme_name() == "light"
        fg = QColor(theme_color(self._fg_dark))
        if self._bg_tone == "green":
            bg = QColor("#dff6e5") if is_light else QColor(35, 134, 54, 48)
        elif self._bg_tone == "blue":
            bg = QColor("#ddf4ff") if is_light else QColor(31, 111, 235, 52)
        else:
            bg = QColor("#fff3dd") if is_light else QColor(210, 153, 29, 44)

        painter.setBrush(bg)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(1, 1, 30, 30), 8, 8)

        if self._kind == "bolt":
            path = QPainterPath()
            path.moveTo(17.5, 7.5)
            path.lineTo(10.5, 17.0)
            path.lineTo(16.0, 17.0)
            path.lineTo(14.5, 24.5)
            path.lineTo(21.5, 15.0)
            path.lineTo(16.0, 15.0)
            path.closeSubpath()
            painter.setBrush(fg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(path)
        elif self._kind == "download":
            pen = QPen(fg, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(16, 8.5), QPointF(16, 19.5))
            painter.drawLine(QPointF(11.8, 15.6), QPointF(16, 19.8))
            painter.drawLine(QPointF(20.2, 15.6), QPointF(16, 19.8))
            painter.drawLine(QPointF(10.5, 23.0), QPointF(21.5, 23.0))
        else:
            # 简洁对话气泡矢量图标，对应「专属赞助群聊」。
            pen = QPen(fg, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            path.moveTo(11.5, 9.5)
            path.lineTo(20.5, 9.5)
            path.quadTo(23.5, 9.5, 23.5, 12.5)
            path.lineTo(23.5, 17.5)
            path.quadTo(23.5, 20.5, 20.5, 20.5)
            path.lineTo(14.8, 20.5)
            path.lineTo(10.5, 23.5)
            path.lineTo(11.2, 20.5)
            path.quadTo(8.5, 20.3, 8.5, 17.5)
            path.lineTo(8.5, 12.5)
            path.quadTo(8.5, 9.5, 11.5, 9.5)
            painter.drawPath(path)
            painter.setBrush(fg)
            painter.setPen(Qt.PenStyle.NoPen)
            for cx in (12.8, 16.0, 19.2):
                painter.drawEllipse(QPointF(cx, 15.0), 1.15, 1.15)
        painter.end()


def show_sponsor_plan_dialog(
    parent,
    style_sheet: str,
    *,
    beta_version: str = "",
    open_sponsor_page: Callable[[str], None] | None = None,
    text_catalog=None,
) -> None:
    """展示赞助计划核心权益；存在更新的测试版时在标题旁显示上线徽章。"""
    catalog = resolve_text_catalog(text_catalog or getattr(parent, "text_catalog", None))
    dialog = QDialog(parent)
    dialog.setObjectName("sponsorPlanDialog")
    dialog.setWindowTitle(catalog.render("ui.settings.sponsor_plan.window_title"))
    dialog.setMinimumWidth(660)
    if style_sheet:
        dialog.setStyleSheet(style_sheet)
    elif hasattr(parent, "_current_style_sheet"):
        dialog.setStyleSheet(parent._current_style_sheet())

    root = QVBoxLayout(dialog)
    root.setContentsMargins(24, 22, 24, 20)
    root.setSpacing(16)

    hero = QVBoxLayout()
    hero.setSpacing(6)
    top_row = QHBoxLayout()
    top_row.setSpacing(10)
    title = plain_label(catalog.render("ui.settings.sponsor_plan.title"))
    title.setStyleSheet(themed_style("font-size:21px;font-weight:700;color:#f0f6fc"))
    top_row.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)

    cleaned_beta = str(beta_version or "").strip()
    if cleaned_beta:
        pill = plain_label(catalog.render("ui.settings.sponsor_plan.beta_badge", version=cleaned_beta))
        pill.setStyleSheet(themed_style(
            "background:#23863622;color:#3fb950;border:1px solid #3fb950;"
            "border-radius:10px;padding:2px 10px;font-size:11px;font-weight:600"
        ))
        top_row.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
    top_row.addStretch()
    hero.addLayout(top_row)

    subtitle = plain_label(catalog.render("ui.settings.sponsor_plan.subtitle"))
    subtitle.setWordWrap(True)
    subtitle.setStyleSheet(themed_style("color:#8b949e;font-size:13px"))
    hero.addWidget(subtitle)
    root.addLayout(hero)

    benefits_row = QHBoxLayout()
    benefits_row.setSpacing(12)
    benefit_specs = (
        ("bolt", "#3fb950", "green", "ui.settings.sponsor_plan.benefit1_title", "ui.settings.sponsor_plan.benefit1_desc"),
        ("download", "#58a6ff", "blue", "ui.settings.sponsor_plan.benefit2_title", "ui.settings.sponsor_plan.benefit2_desc"),
        ("chat", "#d2991d", "amber", "ui.settings.sponsor_plan.benefit3_title", "ui.settings.sponsor_plan.benefit3_desc"),
    )
    for kind, fg_color, bg_tone, title_key, desc_key in benefit_specs:
        card = QFrame()
        card.setObjectName("sponsorBenefitCard")
        card.setStyleSheet(themed_style(
            "QFrame#sponsorBenefitCard{background:#161b22;border:1px solid #30363d;border-radius:10px}"
        ))
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 14, 14, 14)
        card_layout.setSpacing(8)
        card_layout.addWidget(_SponsorBenefitIcon(kind, fg_color, bg_tone))
        card_title = plain_label(catalog.render(title_key))
        card_title.setStyleSheet(themed_style("font-size:14px;font-weight:700;color:#f0f6fc"))
        card_layout.addWidget(card_title)
        card_desc = plain_label(catalog.render(desc_key))
        card_desc.setWordWrap(True)
        card_desc.setStyleSheet(themed_style("font-size:12px;color:#8b949e"))
        card_layout.addWidget(card_desc)
        card_layout.addStretch()
        benefits_row.addWidget(card, 1)
    root.addLayout(benefits_row)

    separator = QFrame()
    separator.setFrameShape(QFrame.Shape.HLine)
    separator.setStyleSheet(themed_style("color:#21262d"))
    root.addWidget(separator)

    footer = QHBoxLayout()
    footer.setSpacing(10)
    hint = plain_label()
    hint.setWordWrap(True)
    hint.setTextFormat(Qt.RichText)
    hint.setOpenExternalLinks(False)
    hint.setTextInteractionFlags(Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)
    # 仅固定的应用内锚点可点击，翻译文本不作为 HTML 执行。
    template = escape(catalog.render("ui.settings.sponsor_plan.footer_navigation", link="__SPONSOR__"))
    link = escape(catalog.render("ui.settings.sponsor_plan.update_link"))
    hint.setText(template.replace("__SPONSOR__", f'<a href="sponsor-update" style="color:#388bfd">{link}</a>'))

    def navigate(anchor):
        if anchor != "sponsor-update":
            return
        dialog.accept()
        parent._go("settings")

        def locate():
            if parent._nav_key_for_index(parent.stack.currentIndex()) == "settings":
                editor = parent._sponsor_key_edit
                parent._settings_scroll.ensureWidgetVisible(editor, 24, 72)
                editor.setFocus(Qt.OtherFocusReason)

        QTimer.singleShot(0, parent, locate)

    hint.linkActivated.connect(navigate)
    hint.setStyleSheet(themed_style("color:#6e7681;font-size:12px"))
    footer.addWidget(hint)
    footer.addStretch()

    sponsor_btn = TextActionButton(catalog.render("ui.settings.sponsor_plan.go_sponsor_btn"))
    sponsor_btn.setObjectName("btnPrimary")
    sponsor_btn.setAutoDefault(False)
    sponsor_btn.setMinimumHeight(36)
    sponsor_btn.setStyleSheet(themed_style(
        "QPushButton#btnPrimary{padding:0 18px;font-size:13px;font-weight:700}"
    ))

    def open_sponsor():
        if callable(open_sponsor_page):
            open_sponsor_page(WUDUDEV_SPONSOR_URL)
            return
        opener = getattr(parent, "_open_url", None)
        if callable(opener):
            opener(WUDUDEV_SPONSOR_URL)
        else:
            QDesktopServices.openUrl(QUrl(WUDUDEV_SPONSOR_URL))

    sponsor_btn.clicked.connect(open_sponsor)

    later_btn = TextActionButton(catalog.render("ui.settings.sponsor_plan.later_btn"))
    later_btn.setAutoDefault(False)
    later_btn.setMinimumHeight(36)
    later_btn.clicked.connect(dialog.reject)

    footer.addWidget(sponsor_btn)
    footer.addWidget(later_btn)
    root.addLayout(footer)

    # 固定逻辑宽度为 680px，避免多行卡片文案的未换行 sizeHint 把弹窗横向撑宽。
    target_width = 680
    layout_height = root.heightForWidth(target_width) if root.hasHeightForWidth() else 325
    preferred = QSize(target_width, max(325, layout_height))
    fit_dialog_to_available_screen(dialog, preferred)
    dialog.exec()
