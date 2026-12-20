# 在工作台内显示一次性紧急公告，不依赖更新渠道、账号或赞助凭证。
import sqlite3
import time
from shiboken6 import isValid
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QPushButton, QScrollArea, QVBoxLayout

from src.app.constants import APP_VERSION, WUDUDEV_API_BASE
from src.app.theme import current_theme_name, themed_style
from src.app.window_geometry import constrained_window_size
from src.integrations.updates.notices import LIMIT, claim_once, decode_notice
from src.ui.common.text_catalog import plain_label


class NoticeOverlay(QFrame):
    def __init__(self, owner, item):
        super().__init__(owner)
        self.host = owner
        self.previous = owner.focusWidget()
        self.setObjectName("urgentShade")
        shade = "rgba(25,43,66,80)" if current_theme_name() == "light" else "rgba(3,7,13,165)"
        self.setStyleSheet("QFrame#urgentShade{background:" + shade + "}")
        self.card = card = QFrame(self)
        card.setObjectName("urgentCard")
        card.setStyleSheet(themed_style(
            "QFrame#urgentCard{background:#161b22;border:1px solid #484f58;border-radius:14px}"
        ))
        layout = QVBoxLayout(card)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(0)
        catalog = owner.text_catalog

        def tr(key, **args):
            return catalog.render("calc.notice." + key, **args)

        def label(row, text, size, color, bold=False):
            widget = plain_label(text)
            widget.setStyleSheet(themed_style(
                f"font-size:{size}px;font-weight:{700 if bold else 400};color:{color};"
                "border:none;background:transparent;padding:0"
            ))
            row.addWidget(widget)
            return widget

        head = QHBoxLayout()
        layout.addLayout(head)
        label(head, tr("important"), 14, "#d29922", True)
        head.addStretch()
        date = datetime.fromtimestamp(item["published_at"], timezone(timedelta(hours=8)))
        label(head, tr("date", date=date.strftime("%Y.%m.%d")), 13, "#8b949e")
        layout.addSpacing(16)
        label(layout, item["title"], 24, "#f0f6fc", True).setWordWrap(True)
        layout.addSpacing(9)
        scope = item["audience"]
        if scope == "exact":
            audience = tr("exact", version=APP_VERSION)
        else:
            audience = tr(scope)
        label(layout, tr("scope", audience=audience), 14, "#d29922").setWordWrap(True)
        layout.addSpacing(19)
        body = plain_label(item["body"])
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        body.setStyleSheet(themed_style("background:transparent;color:#c9d1d9;font-size:15px;border:none;padding:0"))
        body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea,QScrollArea>QWidget{background:transparent;border:none}")
        self.scroll.setWidget(body)
        self.scroll.setFocusPolicy(Qt.StrongFocus)
        layout.addWidget(self.scroll, 1)
        layout.addSpacing(22)
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(themed_style("background:#30363d"))
        layout.addWidget(line)
        layout.addSpacing(18)
        footer = QHBoxLayout()
        footer.setSpacing(10)
        layout.addLayout(footer)
        self.controls = [self.scroll]

        def button(key, action, style, hover):
            btn = QPushButton(tr(key))
            btn.setObjectName("notice_" + key)
            btn.setAutoDefault(False)
            btn.setMinimumHeight(36)
            btn.setStyleSheet(themed_style(
                "QPushButton{font-size:14px;border-radius:7px;padding:0 14px;" + style +
                "}QPushButton:hover{" + hover + "}QPushButton:focus{border:1px solid #58a6ff}"
            ))
            btn.clicked.connect(action)
            footer.addWidget(btn)
            self.controls.append(btn)

        link = "background:transparent;color:#58a6ff;border:none;padding:0 4px;"
        button("github", owner._open_project_homepage, link, "color:#79c0ff")
        button("group", owner._show_group_chat_notice, link, "color:#79c0ff")
        footer.addStretch()
        button("update", self.navigate, "background:#1f6feb;color:white;border:1px solid #388bfd", "background:#388bfd")
        button("ack", self.dismiss, "background:#21262d;color:#f0f6fc;border:1px solid #484f58", "background:#30363d")
        self.reposition()

    def reposition(self):
        self.setGeometry(self.host.rect())
        bounds = constrained_window_size(QSize(604, 640), self.rect(), margin=14)
        self.card.setFixedWidth(bounds.width())
        layout = self.card.layout()
        height = max(50, self.scroll.widget().heightForWidth(max(1, bounds.width()-76)) + 6)
        self.scroll.setMinimumHeight(min(190, height))
        target = layout.totalHeightForWidth(bounds.width())
        self.scroll.setMinimumHeight(32)
        self.card.setFixedHeight(min(bounds.height(), max(300, target + height - max(112, min(190, height)))))
        self.card.move((self.width()-self.card.width())//2, (self.height()-self.card.height())//2)

    def present(self):
        self.show()
        self.raise_()
        self.scroll.setFocus()
        if not self.isVisible():
            return False
        QApplication.instance().installEventFilter(self)
        return True

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.host and kind == QEvent.Resize:
            self.reposition()
        if kind in (QEvent.Shortcut, QEvent.KeyPress, QEvent.KeyRelease) and self.host.isActiveWindow():
            if kind == QEvent.Shortcut:
                return True
            if event.key() in (Qt.Key_Tab, Qt.Key_Backtab):
                if kind == QEvent.KeyPress:
                    focus = QApplication.focusWidget()
                    index = self.controls.index(focus) if focus in self.controls else 0
                    step = -1 if event.modifiers() & Qt.ShiftModifier or event.key()==Qt.Key_Backtab else 1
                    self.controls[(index+step) % len(self.controls)].setFocus()
                return True
            if obj not in self.controls:
                return True
        return False

    def dismiss(self):
        QApplication.instance().removeEventFilter(self)
        self.hide()
        self.deleteLater()
        if self.previous is not None and isValid(self.previous):
            self.previous.setFocus()

    def navigate(self):
        self.dismiss()
        owner = self.host
        owner._go("settings")

        def locate():
            if owner._nav_key_for_index(owner.stack.currentIndex()) == "settings":
                scroll = owner._settings_scroll
                owner._check_update_btn.setFocus()
                top = owner._update_status.parentWidget().mapTo(scroll.widget(), QPoint()).y()
                scroll.verticalScrollBar().setValue(max(0, top - 12))
        QTimer.singleShot(0, owner, locate)


class NoticeController(QObject):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.network = None
        self.reply = None
        self.closed = False
        self.failures = 0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.check)
        self.timer.start(3000)

    def ready(self):
        return (not self.closed and self.host.isVisible() and not self.host.isMinimized()
                and self.host.isActiveWindow() and not QApplication.activeModalWidget()
                and not QApplication.activePopupWidget()
                and not any(w.isVisible() for w in self.host.findChildren(NoticeOverlay)))

    def check(self):
        if self.closed or self.reply is not None:
            return
        if not self.ready():
            self.timer.start(5000)
            return
        if self.network is None:
            self.network = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(WUDUDEV_API_BASE + "/api/versions?view=calc-announcements"))
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        request.setTransferTimeout(6000)
        reply = self.reply = self.network.get(request)
        reply.setReadBufferSize(LIMIT + 1)
        reply.readyRead.connect(self.guard_size)
        reply.finished.connect(self.finished)
        QTimer.singleShot(9000, reply, reply.abort)

    def guard_size(self):
        if self.reply and self.reply.bytesAvailable() > LIMIT:
            self.reply.abort()

    def retry(self):
        delays = (15000, 60000, 180000)
        self.timer.start(delays[self.failures] if self.failures < len(delays) else 900000)
        self.failures += 1

    def finished(self):
        reply, self.reply = self.reply, None
        reply.deleteLater()
        if self.closed:
            return
        if not self.ready():
            self.timer.start(5000)
            return
        if (reply.error() != QNetworkReply.NoError or
                reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) != 200):
            self.retry()
            return
        if self.receive(bytes(reply.readAll())) is False:
            self.retry()
            return
        self.failures = 0
        self.timer.start(900000)

    def receive(self, raw):
        item = decode_notice(raw, APP_VERSION, int(time.time()))
        if not item or not self.ready():
            return
        overlay = NoticeOverlay(self.host, item)
        try:
            if claim_once(self.host.app_context.paths.config_dir, item["id"], present=overlay.present):
                return True
        except (sqlite3.Error, OSError, RuntimeError):
            if overlay.isVisible():
                overlay.dismiss()
            else:
                overlay.deleteLater()
            return False
        overlay.deleteLater()

    def stop(self):
        self.closed = True
        self.timer.stop()
        if self.reply is not None:
            self.reply.abort()
        for overlay in self.host.findChildren(NoticeOverlay):
            if overlay.isVisible():
                overlay.dismiss()
