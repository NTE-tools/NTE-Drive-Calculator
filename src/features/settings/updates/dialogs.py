# 展示更新说明、旧版确认、赞助测试版更新和下载提示，所有动作由注入的 owner 回调决定。
from __future__ import annotations

from html import escape
import re
from typing import Any

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFrame,
    QHBoxLayout, QLineEdit, QMessageBox, QTextBrowser, QVBoxLayout,
)

from src.app.constants import (
    MIRROR_PROJECT_URL,
    NETDISK_DOWNLOAD_LINKS,
    WUDUDEV_SPONSOR_URL,
)
from src.app.theme import themed_style
from src.app.window_geometry import fit_dialog_to_available_screen
from src.ui.common.text_catalog import TextActionButton, plain_label, resolve_text_catalog, rich_label


def update_notes_markdown(message: object) -> str:
    """只规范更新说明的 Markdown 显示，不解释为可执行动作。"""

    text = str(message or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return "此版本没有填写更新说明。"
    normalized_lines: list[str] = []
    lines = text.split("\n")
    for index, line in enumerate(lines):
        # GitHub users often write ``1.修复内容``.  GitHub renders it
        # leniently, while Qt requires a space after the marker to create a
        # separate list item instead of one long paragraph.
        line = re.sub(r"^(\s*\d+)\.(?=\S)", r"\1. ", line)
        line = re.sub(r"^(\s*[-*+])(?=\S)", r"\1 ", line)
        # Qt merges adjacent quote lines into one paragraph.  Keep each
        # support/download call-to-action visibly separate.
        next_line = lines[index + 1] if index + 1 < len(lines) else ""
        if line.lstrip().startswith(">") and next_line.lstrip().startswith(">"):
            line += "  "
        normalized_lines.append(line)
    return "\n".join(normalized_lines)


def should_show_startup_update(update_config: dict, info: dict) -> bool:
    latest = str(info.get("latest") or "")
    if update_config.get("never_remind"):
        return False
    if latest and update_config.get("ignored_version") == latest:
        return False
    return True


def show_update_dialog(parent, style_sheet: str, info: dict, app_version: str, *,
                       show_group, show_netdisk, start_download,
                       start_sponsor_download=None, on_dialog_open=None,
                       text_catalog=None) -> dict:
    latest = str(info.get("latest") or "未知")
    dialog = QDialog(parent)
    dialog.setWindowTitle(resolve_text_catalog(text_catalog).render('ui.settings.show_update_dialog.dialog'))
    dialog.setMinimumSize(620, 480)
    dialog.setStyleSheet(style_sheet)

    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 22, 24, 20)
    layout.setSpacing(16)
    header = QHBoxLayout()
    header.setSpacing(12)
    heading = QVBoxLayout()
    heading.setSpacing(6)
    title = plain_label(resolve_text_catalog(text_catalog).render('ui.settings.show_update_dialog.title', latest=f'{latest}'))
    title.setStyleSheet(themed_style("font-size:21px;font-weight:600;color:#f0f6fc"))
    heading.addWidget(title)
    subtitle = plain_label(resolve_text_catalog(text_catalog).render('ui.settings.show_update_dialog.subtitle', app_version=f'{app_version}', latest=f'{latest}'))
    subtitle.setStyleSheet(themed_style("color:#8b949e"))
    heading.addWidget(subtitle)
    header.addLayout(heading)
    header.addStretch()
    release_url = str(info.get("release_url") or "").strip()
    if release_url.lower().startswith(("https://", "http://")):
        link = rich_label(
            f'<a href="{escape(release_url, quote=True)}">{escape(resolve_text_catalog(text_catalog).render("ui.settings.release_link"))}</a>'
        )
        link.setOpenExternalLinks(True)
        link.setTextInteractionFlags(Qt.TextBrowserInteraction)
        link.setStyleSheet(themed_style("color:#58a6ff"))
        header.addWidget(link, 0, Qt.AlignTop)
    layout.addLayout(header)

    notes_card = QFrame()
    notes_card.setObjectName("updateNotesCard")
    notes_card.setStyleSheet(themed_style(
        "QFrame#updateNotesCard{background:#161b22;border:1px solid #30363d;border-radius:8px}"
    ))
    notes_layout = QVBoxLayout(notes_card)
    notes_layout.setContentsMargins(18, 14, 18, 14)
    notes_layout.setSpacing(8)
    notes_heading = plain_label(resolve_text_catalog(text_catalog).render('ui.settings.show_update_dialog.notes_heading'))
    notes_heading.setStyleSheet(themed_style("font-size:15px;font-weight:600;color:#f0f6fc"))
    notes_layout.addWidget(notes_heading)
    notes = QTextBrowser()
    notes.setObjectName("updateReleaseNotes")
    notes.setReadOnly(True)
    notes.setMinimumHeight(180)
    notes.setFrameShape(QFrame.NoFrame)
    notes.setStyleSheet(themed_style("background:#161b22;border:none;color:#c9d1d9"))
    notes.document().setDocumentMargin(2)
    notes.setOpenExternalLinks(True)
    notes.setTextInteractionFlags(Qt.TextBrowserInteraction)
    notes.setMarkdown(update_notes_markdown(info.get("message")))
    notes_layout.addWidget(notes, 1)
    layout.addWidget(notes_card, 1)

    preferences = QHBoxLayout()
    preferences.setSpacing(24)
    ignore_cb = QCheckBox(resolve_text_catalog(text_catalog).render('ui.settings.show_update_dialog.ignore_cb'))
    never_cb = QCheckBox(resolve_text_catalog(text_catalog).render('ui.settings.show_update_dialog.never_cb'))
    preferences.addWidget(ignore_cb)
    preferences.addWidget(never_cb)
    preferences.addStretch()
    layout.addLayout(preferences)

    separator = QFrame()
    separator.setFrameShape(QFrame.HLine)
    separator.setStyleSheet(themed_style("color:#30363d"))
    layout.addWidget(separator)
    footer = QHBoxLayout()
    footer.setSpacing(10)
    group_button = TextActionButton(resolve_text_catalog(text_catalog).render('settings.page.build_settings_page.group_chat_btn'))
    group_button.setObjectName("updateGroupChatButton")
    group_button.setStyleSheet(themed_style(
        "QPushButton#updateGroupChatButton{background:transparent;border:none;color:#8b949e;padding:0 4px}"
        "QPushButton#updateGroupChatButton:hover{color:#58a6ff}"
    ))
    group_button.setAutoDefault(False)
    group_button.clicked.connect(show_group)
    footer.addWidget(group_button)
    footer.addStretch()
    later_button = TextActionButton(resolve_text_catalog(text_catalog).render('ui.settings.show_update_dialog.later_button'))
    later_button.clicked.connect(dialog.accept)
    later_button.setDefault(True)
    netdisk_button = TextActionButton(resolve_text_catalog(text_catalog).render('settings.page.build_settings_page.netdisk_btn'))
    netdisk_button.setAutoDefault(False)
    mirror_button = TextActionButton(resolve_text_catalog(text_catalog).render('settings.page.build_settings_page.mirror_download_btn'))
    mirror_button.setAutoDefault(False)

    # 仅点击“暂不更新”或右上角关闭按钮才退出弹窗；触发下载/网盘/群聊返回后保持本页。
    def open_netdisk_download():
        show_netdisk(NETDISK_DOWNLOAD_LINKS)

    def request_mirror_download():
        start_download()

    netdisk_button.clicked.connect(open_netdisk_download)
    mirror_button.clicked.connect(request_mirror_download)
    if callable(start_sponsor_download):
        sponsor_button = TextActionButton(
            resolve_text_catalog(text_catalog).render('settings.page.build_settings_page.sponsor_download_btn')
        )
        sponsor_button.setObjectName("btnPrimary")
        sponsor_button.setAutoDefault(False)

        def request_sponsor_download():
            start_sponsor_download()

        sponsor_button.clicked.connect(request_sponsor_download)
        footer.addWidget(sponsor_button)
    footer.addWidget(mirror_button)
    footer.addWidget(netdisk_button)
    footer.addWidget(later_button)
    layout.addLayout(footer)
    fitted = fit_dialog_to_available_screen(dialog, QSize(780, 600))
    notes.setMinimumHeight(min(300, max(140, fitted.height() - 285)))
    if callable(on_dialog_open):
        on_dialog_open(dialog)
    dialog.exec()
    result = {"changed": False}
    if never_cb.isChecked():
        result["never_remind"] = True
        result["changed"] = True
    if ignore_cb.isChecked():
        result["ignored_version"] = latest
        result["changed"] = True
    return result


def show_sponsor_beta_dialog(
    parent,
    style_sheet: str,
    info: dict,
    app_version: str,
    *,
    has_download_right: bool,
    start_sponsor_download,
    open_sponsor_page=None,
    on_dialog_open=None,
    text_catalog=None,
) -> dict:
    """独立的赞助测试版更新弹窗，展示 wududev 测试版说明与权益续费提示。"""
    catalog = resolve_text_catalog(text_catalog)
    latest = str(info.get("latest") or "未知")
    dialog = QDialog(parent)
    dialog.setWindowTitle(catalog.render("ui.settings.sponsor_beta.dialog_title"))
    dialog.setMinimumSize(620, 480)
    dialog.setStyleSheet(style_sheet)

    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 22, 24, 20)
    layout.setSpacing(14)

    header = QHBoxLayout()
    header.setSpacing(12)
    heading = QVBoxLayout()
    heading.setSpacing(6)
    title_row = QHBoxLayout()
    title_row.setSpacing(10)
    badge = plain_label(catalog.render("ui.settings.sponsor_beta.badge"))
    badge.setStyleSheet(themed_style(
        "background:#d2991d22;color:#d2991d;border:1px solid #d2991d;"
        "border-radius:10px;padding:2px 10px;font-size:12px;font-weight:600"
    ))
    title = plain_label(catalog.render("ui.settings.sponsor_beta.title", latest=f"{latest}"))
    title.setStyleSheet(themed_style("font-size:21px;font-weight:600;color:#f0f6fc"))
    title_row.addWidget(badge, 0, Qt.AlignVCenter)
    title_row.addWidget(title, 0, Qt.AlignVCenter)
    title_row.addStretch()
    heading.addLayout(title_row)
    subtitle = plain_label(catalog.render(
        "ui.settings.sponsor_beta.subtitle",
        app_version=f"{app_version}",
        latest=f"{latest}",
    ))
    subtitle.setStyleSheet(themed_style("color:#8b949e"))
    heading.addWidget(subtitle)
    header.addLayout(heading, 1)
    layout.addLayout(header)

    if not has_download_right:
        renewal_card = QFrame()
        renewal_card.setObjectName("sponsorRenewalCard")
        renewal_card.setStyleSheet(themed_style(
            "QFrame#sponsorRenewalCard{background:#d2991d22;border:1px solid #d2991d;border-radius:8px}"
        ))
        renewal_layout = QHBoxLayout(renewal_card)
        renewal_layout.setContentsMargins(14, 10, 14, 10)
        renewal_layout.setSpacing(10)
        renewal_text = plain_label(catalog.render("ui.settings.sponsor_beta.renewal_notice"))
        renewal_text.setWordWrap(True)
        renewal_text.setStyleSheet(themed_style("color:#d2991d;font-size:13px;font-weight:600"))
        renewal_layout.addWidget(renewal_text, 1)
        layout.addWidget(renewal_card)

    notes_card = QFrame()
    notes_card.setObjectName("sponsorBetaNotesCard")
    notes_card.setStyleSheet(themed_style(
        "QFrame#sponsorBetaNotesCard{background:#161b22;border:1px solid #30363d;border-radius:8px}"
    ))
    notes_layout = QVBoxLayout(notes_card)
    notes_layout.setContentsMargins(18, 14, 18, 14)
    notes_layout.setSpacing(8)
    notes_heading = plain_label(catalog.render("ui.settings.sponsor_beta.notes_heading"))
    notes_heading.setStyleSheet(themed_style("font-size:15px;font-weight:600;color:#f0f6fc"))
    notes_layout.addWidget(notes_heading)
    notes = QTextBrowser()
    notes.setObjectName("sponsorBetaReleaseNotes")
    notes.setReadOnly(True)
    notes.setMinimumHeight(180)
    notes.setFrameShape(QFrame.NoFrame)
    notes.setStyleSheet(themed_style("background:#161b22;border:none;color:#c9d1d9"))
    notes.document().setDocumentMargin(2)
    notes.setOpenExternalLinks(True)
    notes.setTextInteractionFlags(Qt.TextBrowserInteraction)
    notes.setMarkdown(update_notes_markdown(info.get("message")))
    notes_layout.addWidget(notes, 1)
    layout.addWidget(notes_card, 1)

    preferences = QHBoxLayout()
    preferences.setSpacing(24)
    ignore_cb = QCheckBox(catalog.render("ui.settings.show_update_dialog.ignore_cb"))
    never_cb = QCheckBox(catalog.render("ui.settings.show_update_dialog.never_cb"))
    preferences.addWidget(ignore_cb)
    preferences.addWidget(never_cb)
    preferences.addStretch()
    layout.addLayout(preferences)

    separator = QFrame()
    separator.setFrameShape(QFrame.HLine)
    separator.setStyleSheet(themed_style("color:#30363d"))
    layout.addWidget(separator)

    footer = QHBoxLayout()
    footer.setSpacing(10)
    sponsor_link_btn = TextActionButton(
        catalog.render(
            "ui.settings.sponsor_beta.renew_btn"
            if not has_download_right
            else "ui.settings.sponsor_beta.open_sponsor_btn"
        )
    )
    if not has_download_right:
        sponsor_link_btn.setObjectName("btnNew")
    else:
        sponsor_link_btn.setStyleSheet(themed_style(
            "QPushButton{background:transparent;border:none;color:#8b949e;padding:0 4px}"
            "QPushButton:hover{color:#58a6ff}"
        ))

    def open_sponsor():
        if callable(open_sponsor_page):
            open_sponsor_page(WUDUDEV_SPONSOR_URL)
        else:
            QDesktopServices.openUrl(QUrl(WUDUDEV_SPONSOR_URL))

    sponsor_link_btn.setAutoDefault(False)
    sponsor_link_btn.clicked.connect(open_sponsor)

    later_button = TextActionButton(catalog.render("ui.settings.show_update_dialog.later_button"))
    later_button.clicked.connect(dialog.accept)
    later_button.setDefault(True)

    if has_download_right:
        download_button = TextActionButton(catalog.render("settings.page.build_settings_page.sponsor_download_btn"))
        download_button.setAutoDefault(False)
        download_button.setObjectName("btnPrimary")

        def request_download():
            start_sponsor_download()

        download_button.clicked.connect(request_download)
        footer.addWidget(sponsor_link_btn)
        footer.addStretch()
        footer.addWidget(download_button)
        footer.addWidget(later_button)
    else:
        footer.addStretch()
        footer.addWidget(sponsor_link_btn)
        footer.addWidget(later_button)
    layout.addLayout(footer)

    fitted = fit_dialog_to_available_screen(dialog, QSize(780, 600))
    notes.setMinimumHeight(min(300, max(140, fitted.height() - 300)))
    if callable(on_dialog_open):
        on_dialog_open(dialog)
    dialog.exec()
    result = {"changed": False}
    if never_cb.isChecked():
        result["never_remind"] = True
        result["changed"] = True
    if ignore_cb.isChecked():
        result["ignored_version"] = latest
        result["changed"] = True
    return result


def _prompt_update_credential_dialog(
    self,
    *,
    window_title: str,
    badge_text: str,
    accent: str,
    title_text: str,
    subtitle_text: str,
    step1_title: str,
    step1_desc: str,
    get_url: str,
    open_get_label: str,
    step2_title: str,
    encrypted_tag: str,
    placeholder: str,
    show_label: str,
    hide_label: str,
    hint: str,
    confirm_label: str,
    cancel_label: str,
) -> str | None:
    """两步引导卡片弹窗：打开获取页、回填凭据并立即加密保存开始下载。"""
    dialog = QDialog(self)
    dialog.setWindowTitle(window_title)
    dialog.setMinimumWidth(520)
    if hasattr(self, "_current_style_sheet"):
        dialog.setStyleSheet(self._current_style_sheet())

    is_green = accent == "green"
    badge_fg = "#3fb950" if is_green else "#58a6ff"
    badge_bg = "#23863622" if is_green else "#1f6feb33"
    step_bg = "#1b3a24" if is_green else "#0d1f35"

    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 22, 24, 20)
    layout.setSpacing(14)

    header = QVBoxLayout()
    header.setSpacing(6)
    title_row = QHBoxLayout()
    title_row.setSpacing(10)
    title_label = plain_label(title_text)
    title_label.setStyleSheet(themed_style("font-size:19px;font-weight:700;color:#f0f6fc"))
    badge = plain_label(badge_text)
    badge.setStyleSheet(themed_style(
        f"background:{badge_bg};color:{badge_fg};border:1px solid {badge_fg};"
        "border-radius:9px;padding:2px 10px;font-size:11px;font-weight:600"
    ))
    title_row.addWidget(title_label, 0, Qt.AlignmentFlag.AlignVCenter)
    title_row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
    title_row.addStretch()
    header.addLayout(title_row)
    subtitle_label = plain_label(subtitle_text)
    subtitle_label.setStyleSheet(themed_style("color:#8b949e;font-size:13px"))
    header.addWidget(subtitle_label)
    layout.addLayout(header)

    def _step_badge(number: str):
        chip = plain_label(number)
        chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip.setFixedSize(22, 22)
        chip.setStyleSheet(themed_style(
            f"background:{step_bg};color:{badge_fg};border:1px solid {badge_fg};"
            "border-radius:11px;font-size:12px;font-weight:700"
        ))
        return chip

    card_qss = themed_style(
        "QFrame#credentialStepCard{background:#161b22;border:1px solid #30363d;border-radius:10px}"
    )

    step1_card = QFrame()
    step1_card.setObjectName("credentialStepCard")
    step1_card.setStyleSheet(card_qss)
    step1_row = QHBoxLayout(step1_card)
    step1_row.setContentsMargins(16, 14, 16, 14)
    step1_row.setSpacing(14)
    step1_text = QVBoxLayout()
    step1_text.setSpacing(5)
    step1_head = QHBoxLayout()
    step1_head.setSpacing(8)
    step1_head.addWidget(_step_badge("1"))
    step1_title_lbl = plain_label(step1_title)
    step1_title_lbl.setStyleSheet(themed_style("font-size:14px;font-weight:600;color:#f0f6fc"))
    step1_head.addWidget(step1_title_lbl)
    step1_head.addStretch()
    step1_text.addLayout(step1_head)
    step1_desc_lbl = plain_label(step1_desc)
    step1_desc_lbl.setWordWrap(True)
    step1_desc_lbl.setStyleSheet(themed_style("color:#8b949e;font-size:12px;padding-left:30px"))
    step1_text.addWidget(step1_desc_lbl)
    step1_row.addLayout(step1_text, 1)

    open_btn = TextActionButton(open_get_label)
    open_btn.setAutoDefault(False)
    open_btn.setMinimumHeight(34)
    if is_green:
        open_btn.setStyleSheet(themed_style(
            "QPushButton{background:#23863622;color:#3fb950;border:1px solid #2ea043;"
            "border-radius:6px;padding:6px 14px;font-size:12px;font-weight:600}"
            "QPushButton:hover{background:#238636;color:#ffffff}"
        ))
    else:
        open_btn.setObjectName("btnAction")

    def open_target():
        opener = getattr(self, "_open_url", None)
        if callable(opener):
            opener(get_url)
        else:
            QDesktopServices.openUrl(QUrl(get_url))

    open_btn.clicked.connect(open_target)
    step1_row.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignVCenter)
    layout.addWidget(step1_card)

    step2_card = QFrame()
    step2_card.setObjectName("credentialStepCard")
    step2_card.setStyleSheet(card_qss)
    step2_layout = QVBoxLayout(step2_card)
    step2_layout.setContentsMargins(16, 14, 16, 14)
    step2_layout.setSpacing(10)
    step2_head = QHBoxLayout()
    step2_head.setSpacing(8)
    step2_head.addWidget(_step_badge("2"))
    step2_title_lbl = plain_label(step2_title)
    step2_title_lbl.setStyleSheet(themed_style("font-size:14px;font-weight:600;color:#f0f6fc"))
    step2_head.addWidget(step2_title_lbl)
    step2_head.addStretch()
    tag_lbl = plain_label(encrypted_tag)
    tag_lbl.setStyleSheet(themed_style(
        "color:#8b949e;background:#21262d;border:1px solid #30363d;"
        "border-radius:8px;padding:2px 8px;font-size:11px"
    ))
    step2_head.addWidget(tag_lbl)
    step2_layout.addLayout(step2_head)

    input_row = QHBoxLayout()
    input_row.setSpacing(8)
    editor = QLineEdit()
    editor.setEchoMode(QLineEdit.EchoMode.Password)
    editor.setClearButtonEnabled(True)
    editor.setPlaceholderText(placeholder)
    editor.setMinimumHeight(36)
    toggle_btn = TextActionButton(show_label)
    toggle_btn.setCheckable(True)
    toggle_btn.setAutoDefault(False)
    toggle_btn.setMinimumHeight(36)

    def toggle_echo(checked: bool):
        editor.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
        toggle_btn.setText(hide_label if checked else show_label)

    toggle_btn.toggled.connect(toggle_echo)
    input_row.addWidget(editor, 1)
    input_row.addWidget(toggle_btn)
    step2_layout.addLayout(input_row)

    hint_label = plain_label(hint)
    hint_label.setWordWrap(True)
    hint_label.setStyleSheet(themed_style("color:#8b949e;font-size:12px"))
    step2_layout.addWidget(hint_label)
    layout.addWidget(step2_card)

    separator = QFrame()
    separator.setFrameShape(QFrame.Shape.HLine)
    separator.setStyleSheet(themed_style("color:#21262d"))
    layout.addWidget(separator)

    footer = QHBoxLayout()
    footer.setSpacing(10)
    footer.addStretch()
    confirm_button = TextActionButton(confirm_label)
    confirm_button.setObjectName("btnPrimary" if is_green else "btnNew")
    if not is_green:
        confirm_button.setStyleSheet(themed_style(
            "QPushButton#btnNew:disabled{background:#0d1f35;color:#6e7681;border:1px solid #1f6feb}"
        ))
    confirm_button.setEnabled(False)
    confirm_button.setDefault(True)
    confirm_button.setMinimumHeight(34)
    cancel_button = TextActionButton(cancel_label)
    cancel_button.setAutoDefault(False)
    cancel_button.setMinimumHeight(34)
    editor.textChanged.connect(lambda text: confirm_button.setEnabled(bool(text.strip())))
    confirm_button.clicked.connect(lambda: dialog.accept() if editor.text().strip() else None)
    cancel_button.clicked.connect(dialog.reject)
    footer.addWidget(confirm_button)
    footer.addWidget(cancel_button)
    layout.addLayout(footer)

    fit_dialog_to_available_screen(dialog, QSize(580, 380))
    editor.setFocus()
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    entered = editor.text().strip()
    return entered or None


def _show_mirror_cdk_required_dialog(self) -> str | None:
    catalog = resolve_text_catalog(getattr(self, 'text_catalog', None))
    return _prompt_update_credential_dialog(
        self,
        window_title=catalog.render('settings.page.build_settings_page.mirror_download_btn'),
        badge_text=catalog.render("ui.settings.mirror.prompt_badge"),
        accent="blue",
        title_text=catalog.render("ui.settings.mirror.prompt_title"),
        subtitle_text=catalog.render("ui.settings.mirror.prompt_subtitle"),
        step1_title=catalog.render("ui.settings.mirror.step1_title"),
        step1_desc=catalog.render("ui.settings.mirror.step1_desc"),
        get_url=MIRROR_PROJECT_URL,
        open_get_label=catalog.render("ui.settings.updates.open_get_page_btn"),
        step2_title=catalog.render("ui.settings.updates.step2_title"),
        encrypted_tag=catalog.render("ui.settings.updates.local_encrypted_tag"),
        placeholder=catalog.render("ui.settings.mirror.cdk_input_placeholder"),
        show_label=catalog.render("ui.settings.updates.show_secret_btn"),
        hide_label=catalog.render("ui.settings.updates.hide_secret_btn"),
        hint=catalog.render("ui.settings.updates.credential_save_hint"),
        confirm_label=catalog.render("ui.settings.updates.save_and_download_btn"),
        cancel_label=catalog.render("common.cancel"),
    )


def _mirror_project_link_text(action: str, *, text_catalog=None) -> str:
    """复用公共项目页链接，只提供浏览器入口，不自动执行安装。"""
    return (
        escape(resolve_text_catalog(text_catalog).render("ui.settings.mirror.project_line", action=action))
        + f'<a href="{escape(MIRROR_PROJECT_URL, quote=True)}">{escape(MIRROR_PROJECT_URL)}</a>'
    )


def _sponsor_page_link_text(action: str, *, text_catalog=None) -> str:
    return (
        escape(resolve_text_catalog(text_catalog).render("ui.settings.wududev.sponsor_line", action=action))
        + f'<a href="{escape(WUDUDEV_SPONSOR_URL, quote=True)}">{escape(WUDUDEV_SPONSOR_URL)}</a>'
    )


def _show_sponsor_key_required_dialog(self) -> str | None:
    catalog = resolve_text_catalog(getattr(self, "text_catalog", None))
    return _prompt_update_credential_dialog(
        self,
        window_title=catalog.render("settings.page.build_settings_page.sponsor_download_btn"),
        badge_text=catalog.render("ui.settings.wududev.prompt_badge"),
        accent="green",
        title_text=catalog.render("ui.settings.wududev.prompt_title"),
        subtitle_text=catalog.render("ui.settings.wududev.prompt_subtitle"),
        step1_title=catalog.render("ui.settings.wududev.step1_title"),
        step1_desc=catalog.render("ui.settings.wududev.step1_desc"),
        get_url=WUDUDEV_SPONSOR_URL,
        open_get_label=catalog.render("ui.settings.updates.open_get_page_btn"),
        step2_title=catalog.render("ui.settings.updates.step2_title"),
        encrypted_tag=catalog.render("ui.settings.updates.local_encrypted_tag"),
        placeholder=catalog.render("ui.settings.wududev.key_input_placeholder"),
        show_label=catalog.render("ui.settings.updates.show_secret_btn"),
        hide_label=catalog.render("ui.settings.updates.hide_secret_btn"),
        hint=catalog.render("ui.settings.updates.credential_save_hint"),
        confirm_label=catalog.render("ui.settings.updates.save_and_download_btn"),
        cancel_label=catalog.render("common.cancel"),
    )


def _confirm_sponsor_version_credit_dialog(self: Any, version_label: str) -> bool:
    catalog = resolve_text_catalog(getattr(self, "text_catalog", None))
    dialog = QMessageBox(self)
    dialog.setTextFormat(Qt.PlainText)
    dialog.setIcon(QMessageBox.Icon.Question)
    dialog.setWindowTitle(catalog.render("ui.settings.wududev.credit_confirm_title"))
    dialog.setText(catalog.render("ui.settings.wududev.credit_confirm_heading"))
    dialog.setInformativeText(catalog.render("ui.settings.wududev.credit_confirm_body", version=f"{version_label}"))
    confirm = dialog.addButton(catalog.render("ui.settings.wududev.credit_confirm_accept"), QMessageBox.ButtonRole.AcceptRole)
    cancel = dialog.addButton(catalog.render("common.cancel"), QMessageBox.ButtonRole.RejectRole)
    dialog.setDefaultButton(cancel)
    dialog.setEscapeButton(cancel)
    if hasattr(self, "_current_style_sheet"):
        dialog.setStyleSheet(self._current_style_sheet())
    fit_dialog_to_available_screen(dialog, QSize(490, 220))
    dialog.exec()
    return dialog.clickedButton() is confirm


def _show_sponsor_download_error_dialog(self: Any, summary: str) -> None:
    catalog = resolve_text_catalog(getattr(self, "text_catalog", None))
    dialog = QDialog(self)
    dialog.setWindowTitle(catalog.render("settings.page.build_settings_page.sponsor_download_btn"))
    dialog.setMinimumWidth(460)
    if hasattr(self, "_current_style_sheet"):
        dialog.setStyleSheet(self._current_style_sheet())
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(10)
    message = plain_label(summary)
    message.setWordWrap(True)
    layout.addWidget(message)
    link = rich_label(_sponsor_page_link_text(catalog.render("ui.settings.wududev.visit_sponsor"), text_catalog=catalog))
    link.setWordWrap(True)
    link.setTextFormat(Qt.TextFormat.RichText)
    link.setOpenExternalLinks(True)
    link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    layout.addWidget(link)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok)
    buttons.accepted.connect(dialog.accept)
    layout.addWidget(buttons)
    fit_dialog_to_available_screen(dialog, QSize(490, 220))
    dialog.exec()


def _confirm_mirror_older_version_download(self: Any, current: str, latest: str) -> bool:
    dialog = QMessageBox(self)
    dialog.setTextFormat(Qt.PlainText)
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setWindowTitle(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.confirm_mirror_older_version_download.dialog'))
    dialog.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.confirm_mirror_older_version_download.dialog_2'))
    dialog.setInformativeText(
        resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.confirm_mirror_older_version_download.dialog_3', current=f'{current}', latest=f'{latest}')
    )
    download = dialog.addButton(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.confirm_mirror_older_version_download.download'), QMessageBox.ButtonRole.AcceptRole)
    cancel = dialog.addButton(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('common.cancel'), QMessageBox.ButtonRole.RejectRole)
    dialog.setDefaultButton(cancel)
    dialog.setEscapeButton(cancel)
    if hasattr(self, "_current_style_sheet"):
        dialog.setStyleSheet(self._current_style_sheet())
    fit_dialog_to_available_screen(dialog, QSize(490, 210))
    QApplication.beep()
    dialog.exec()
    return dialog.clickedButton() is download


def _show_mirror_project_download_dialog(self: Any, summary: str) -> None:
    """下载失败保留可重试状态，并提供显式项目页入口。"""
    dialog = QDialog(self)
    dialog.setWindowTitle(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('settings.page.build_settings_page.mirror_download_btn'))
    dialog.setMinimumWidth(460)
    if hasattr(self, "_current_style_sheet"):
        dialog.setStyleSheet(self._current_style_sheet())
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(10)
    message = plain_label(summary)
    message.setWordWrap(True)
    layout.addWidget(message)
    link = rich_label(_mirror_project_link_text(resolve_text_catalog(getattr(self, "text_catalog", None)).render("ui.settings.mirror.try_download"), text_catalog=getattr(self, "text_catalog", None)))
    link.setWordWrap(True)
    link.setTextFormat(Qt.TextFormat.RichText)
    link.setOpenExternalLinks(True)
    link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    layout.addWidget(link)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok)
    buttons.accepted.connect(dialog.accept)
    layout.addWidget(buttons)
    dialog.exec()
