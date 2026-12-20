# 独占 Calc 更新的请求、取消、账号代次、物理退场与单次安装器派发。
from __future__ import annotations

from dataclasses import dataclass, field
from threading import Event
import uuid

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from src.app.constants import APP_VERSION, GITHUB_RELEASES_URL, MIRROR_UPDATE_API, WUDUDEV_API_BASE
from src.domain.localization.catalog import localized_text
from src.integrations.updates.mirror import (
    InstallerReceipt, UpdateDownloadBusy, UpdateDownloadCancelled, discard_installer,
    download_update_installer, fetch_update_info, is_newer_version, launch_installer,
)
from src.integrations.updates.wududev import (
    fetch_wududev_versions, key_has_version_right, lookup_wududev_key, redeem_wududev_download,
)
from src.observability import OperationContext, log_event
from src.ui.common.text_catalog import plain_tooltip, resolve_text_catalog
from . import dialogs


@dataclass(eq=False)
class _Request:
    identity: tuple
    kind: str
    manual: bool = True
    source: str = "mirror"
    cancelled: Event = field(default_factory=Event)
    dispatched: bool = False
    sponsor_key: str = ""
    sponsor_version_id: str = ""
    sponsor_version: str = ""
    sponsor_request_id: str = ""
    sponsor_credit_confirmed: bool = False
    target: dict = field(default_factory=dict)
    checks: dict = field(default_factory=dict)
    silent: bool = False
    operation: OperationContext = field(init=False)

    def __post_init__(self):
        self.operation = OperationContext.create("update", account_id=self.identity[0],
                                                 context_generation=self.identity[1])


class _UpdateWorker(QThread):
    progress = Signal(object, object)

    def __init__(self, request, target, parent):
        super().__init__(parent)
        self.request, self.target = request, target
        self.result = self.error = None

    def run(self):
        try:
            self.result = self.target(self)
        except UpdateDownloadCancelled:
            self.request.cancelled.set()
        except UpdateDownloadBusy as busy:
            self.error = str(busy)
        except Exception as error:
            # urllib 错误及 traceback 可能含短期地址或凭据：不交给通用 WorkerThread 原文日志。
            self.error = localized_text(getattr(self, 'text_catalog', None), 'auto.features.settings.updates.controller.run.ff34a727d', '更新操作失败（{name}），请稍后重试。', name=f'{type(error).__name__}')


class CalcUpdateController(QObject):
    """UI 线程拥有状态；worker 只消费冻结参数，结果必须等物理 finished 后交付。"""

    def __init__(self, *, identity_provider, load_settings, save_settings, style_sheet,
                 show_group, show_netdisk, request_close, parent, update_channel="installer",
                 credential_store=None, text_catalog=None):
        super().__init__(parent)
        self.text_catalog = resolve_text_catalog(text_catalog)
        if update_channel not in {"installer", "manual", "platform"}:
            raise ValueError("unsupported distribution update channel")  # ui-text: internal
        # 发行身份由组合根冻结注入，不根据启动进程、目录或下载 URL 猜测。
        self._update_channel = update_channel
        self._identity = identity_provider
        self._load, self._save = load_settings, save_settings
        self._credentials = credential_store
        self._style, self._show_group, self._show_netdisk = style_sheet, show_group, show_netdisk
        self._request_close = request_close
        self._closed = False
        self._workers = set()
        self._check = self._download = None
        self._view = self._sponsor_view = self._guide_buttons = self._progress_dialog = None
        self._active_update_dialog = None
        self._sponsor_banner_callback = None
        self._latest_beta_version = ""
        self._pending_launch = self._pending_prompt = None
        self._startup_identity = None
        self._startup_timer = self._timer(self._startup_ready, 1200)
        self._prompt_timer = self._timer(self._show_pending, 1200)
        self._launch_timer = self._timer(self._dispatch, 150)

    def _timer(self, callback, interval):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(interval)
        timer.timeout.connect(callback)
        return timer

    def bind_view(self, *, status, check_button, download_button, cdk_editor,
                  sponsor_download_button=None, sponsor_key_editor=None,
                  mirror_guide_button=None, sponsor_guide_button=None):
        self._view = status, check_button, download_button, cdk_editor
        if sponsor_download_button is not None or sponsor_key_editor is not None:
            self._sponsor_view = sponsor_download_button, sponsor_key_editor
        else:
            self._sponsor_view = None
        self._guide_buttons = tuple(btn for btn in (mirror_guide_button, sponsor_guide_button) if btn is not None)
        self.rebuild_account()

    def bind_sponsor_banner(self, callback) -> None:
        self._sponsor_banner_callback = callback

    def open_sponsor_plan_dialog(self) -> None:
        """从顶部「赞助计划」按钮打开核心权益与测试版上线提示弹窗。"""
        from src.features.settings.updates.sponsor_plan_dialog import show_sponsor_plan_dialog
        show_sponsor_plan_dialog(
            self.parent(),
            self._style(),
            beta_version=self._latest_beta_version,
            text_catalog=getattr(self, "text_catalog", None),
        )

    def configure_distribution_links(self, *, homepage_button, netdisk_button):
        if self._update_channel == "installer":
            return
        netdisk_button.setEnabled(False)
        netdisk_button.setToolTip(plain_tooltip(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.configure_distribution_links.netdisk_button')))
        if self._update_channel == "platform":
            homepage_button.setEnabled(False)
            homepage_button.setToolTip(plain_tooltip(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.configure_distribution_links.homepage_button')))
        else:
            homepage_button.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.configure_distribution_links.homepage_button_2'))

    def _status(self, text):
        if self._view is not None:
            self._view[0].setText(text)

    def _buttons(self):
        catalog = resolve_text_catalog(getattr(self, 'text_catalog', None))
        installer_mode = self._update_channel == "installer"
        if self._view is not None:
            self._view[1].setEnabled(not self._closed and self._check is None)
            self._view[1].setText(catalog.render('settings.page.build_settings_page.check_update_btn') if installer_mode else catalog.render('ui.settings.buttons.view_1'))
            self._view[2].setEnabled(installer_mode and not self._closed and self._download is None)
            self._view[2].setToolTip(plain_tooltip(catalog.render('ui.settings.buttons.view_2') if not installer_mode else ""))
            self._view[3].setEnabled(installer_mode and not self._closed)
        if self._sponsor_view is not None:
            sponsor_btn, sponsor_edit = self._sponsor_view
            if sponsor_btn is not None:
                sponsor_btn.setEnabled(installer_mode and not self._closed and self._download is None)
                sponsor_btn.setToolTip(plain_tooltip(catalog.render('ui.settings.buttons.view_2') if not installer_mode else ""))
            if sponsor_edit is not None:
                sponsor_edit.setEnabled(installer_mode and not self._closed)
        for guide_button in self._guide_buttons or ():
            guide_button.setEnabled(installer_mode and not self._closed)
            guide_button.setToolTip(plain_tooltip(catalog.render('ui.settings.buttons.view_2') if not installer_mode else ""))

    def _portable_status(self):
        if self._update_channel == "platform":
            return (localized_text(getattr(self, 'text_catalog', None), 'auto.features.settings.updates.controller.portable_status.ffd201868', '当前版本: {app_version}（平台托管便携版）\n请在分发平台更新或修复，并先退出本程序；此处不检查或下载竞争更新。\nMirror 当前仅提供安装器，不适用于便携版。', app_version=f'{APP_VERSION}'))
        return (localized_text(getattr(self, 'text_catalog', None), 'auto.features.settings.updates.controller.portable_status.f5f39c34b', '当前版本: {app_version}（手动便携版）\n请从可信发布渠道获取对应便携 ZIP，退出程序后完整覆盖，保留 userdata。\n若渠道仅提供安装器，请等待便携包；Mirror 当前仅提供安装器，不作为便携更新。', app_version=f'{APP_VERSION}'))

    def _current(self, request):
        return (not self._closed and not request.cancelled.is_set()
                and request.identity == self._identity()
                and (request is self._check or request is self._download))

    def _log(self, request, event, message, **fields):
        log_event("INFO", event, message, request.operation, **fields)

    def _spawn(self, request, phase, target):
        worker = _UpdateWorker(request, target, self)
        self._workers.add(worker)
        worker.progress.connect(lambda current, total: self._progress(request, current, total))
        worker.finished.connect(lambda: self._finished(worker, phase))
        worker.start()

    def is_running(self):
        # finished 槽尚未消费的终态也须保留：窗口不能提前析构仍被 Qt 回调引用的 owner。
        return bool(self._workers)

    def _read_credential(self, key: str) -> str:
        if self._credentials is not None:
            return self._credentials.get(key)
        return str(self._load().get(key) or "").strip()

    def _write_credential(self, key: str, value: str) -> str:
        cleaned = str(value or "").strip()
        if self._credentials is not None:
            return self._credentials.set(key, cleaned)
        settings = dict(self._load())
        if cleaned != str(settings.get(key) or ""):
            settings[key] = cleaned
            self._save(settings)
        return cleaned

    def startup(self):
        if self._update_channel != "installer":
            self._status(self._portable_status())
            return
        if not self._closed and (self._sponsor_banner_callback or not self._load().get("never_remind")):
            self._startup_identity = self._identity()
            self._startup_timer.start()

    def _startup_ready(self):
        if self._closed or self._startup_identity != self._identity():
            return
        if QApplication.activeModalWidget() is not None:
            self._startup_timer.start()
        else:
            self.check(manual=False)

    @staticmethod
    def _check_sponsor(request, sponsor_key):
        info = fetch_wududev_versions(WUDUDEV_API_BASE, APP_VERSION, cancel_check=request.cancelled.is_set)
        beta = info.get("beta") or (info if info.get("is_test") else {})
        lookup = {}
        if sponsor_key and beta.get("newer"):
            lookup = lookup_wududev_key(WUDUDEV_API_BASE, sponsor_key, APP_VERSION,
                                        cancel_check=request.cancelled.is_set)
        return dict(sponsor=info, sponsor_beta_eligible=lookup.get("status") == "valid",
                    sponsor_has_right=key_has_version_right(lookup, str(beta.get("version_id") or "")),
                    sponsor_key_invalid=lookup.get("status") == "invalid")

    def _check_result(self, request, phase, result):
        # 各任务独立结束。标题栏不等 Mirror，弹窗等两路有界请求后只选一次。
        request.checks[phase] = result or {}
        if phase == "sponsor_check":
            info = request.checks[phase].get("sponsor") or {}
            beta = info.get("beta") or (info if info.get("is_test") else {})
            if info.get("has_release") or info.get("code") == "VERSION_NOT_FOUND":
                self._latest_beta_version = beta["latest"] if beta.get("newer") else ""
                if self._sponsor_banner_callback:
                    self._sponsor_banner_callback(bool(self._latest_beta_version)
                                                  and not request.checks[phase].get("sponsor_has_right"))
        if len(request.checks) == 2:
            if request.silent:
                self._end(request)
            else:
                self._checked(request, dict(request.checks["sponsor_check"], mirror=request.checks["mirror_check"]))

    def check(self, _checked=False, *, manual=True):
        if self._closed or self._check is not None:
            return
        if manual:
            self._startup_timer.stop()
        if self._update_channel != "installer":
            self._status(self._portable_status())
            return
        sponsor_key = self.save_sponsor_key() if self._sponsor_view else self._read_credential("sponsor_key")
        request = self._check = _Request(self._identity(), "check", manual)
        request.silent = not manual and bool(self._load().get("never_remind"))
        self._buttons()
        if not request.silent:
            self._status(self.text_catalog.render('ui.settings.check.self'))
            self._log(request, "update.check_started", "开始检查更新", trigger="manual" if manual else "startup")
            self._spawn(request, "mirror_check", lambda _: fetch_update_info(
                MIRROR_UPDATE_API, APP_VERSION, cancel_check=request.cancelled.is_set))
        else:
            request.checks["mirror_check"] = {}
        if sponsor_key or self._sponsor_banner_callback or self._sponsor_view or request.silent:
            self._spawn(request, "sponsor_check", lambda _: self._check_sponsor(request, sponsor_key))
        else:
            request.checks["sponsor_check"] = {}

    def save_cdk(self):
        if self._closed or self._view is None or self._update_channel != "installer":
            return ""
        return self._write_credential("mirror_cdk", self._view[3].text())

    def save_sponsor_key(self):
        if self._closed or self._sponsor_view is None or self._update_channel != "installer":
            return ""
        editor = self._sponsor_view[1]
        if editor is None:
            return ""
        return self._write_credential("sponsor_key", editor.text())

    def start_download(self, _checked=False, *, target=None):
        if self._closed or self._download is not None:
            return
        if self._update_channel != "installer":
            self._status(self._portable_status())
            return
        cdk = self.save_cdk() if self._view else self._read_credential("mirror_cdk")
        if not cdk:
            entered = dialogs._show_mirror_cdk_required_dialog(self.parent())
            if not entered or self._closed or self._download is not None:
                return
            cdk = self._write_credential("mirror_cdk", entered)
            if self._view is not None:
                self._view[3].setText(cdk)
            if not cdk:
                return
        request = self._download = _Request(self._identity(), "download", source="mirror", target=dict(target or {}))
        self._buttons()
        self._status(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.start_download.self'))
        self._log(request, "update.download_request_started", "开始请求更新下载地址", source="mirror")
        self._spawn(request, "address", lambda _worker: fetch_update_info(
            MIRROR_UPDATE_API, APP_VERSION, cdk=cdk, cancel_check=request.cancelled.is_set))

    def start_sponsor_download(self, _checked=False, *, target=None):
        if self._closed or self._download is not None:
            return
        if self._update_channel != "installer":
            self._status(self._portable_status())
            return
        sponsor_key = self.save_sponsor_key() if self._sponsor_view else self._read_credential("sponsor_key")
        if not sponsor_key:
            entered = dialogs._show_sponsor_key_required_dialog(self.parent())
            if not entered or self._closed or self._download is not None:
                return
            sponsor_key = self._write_credential("sponsor_key", entered)
            if self._sponsor_view is not None and self._sponsor_view[1] is not None:
                self._sponsor_view[1].setText(sponsor_key)
            if not sponsor_key:
                return
        request = self._download = _Request(self._identity(), "download", source="sponsor", sponsor_key=sponsor_key, target=dict(target or {}))
        self._buttons()
        self._status(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.wududev.fetching_catalog'))
        self._log(request, "update.download_request_started", "开始请求更新下载地址", source="sponsor")
        self._spawn(request, "sponsor_catalog", lambda _worker: fetch_wududev_versions(
            WUDUDEV_API_BASE, APP_VERSION, cancel_check=request.cancelled.is_set))

    def _finished(self, worker, phase):
        self._workers.discard(worker)
        request, result, error = worker.request, worker.result, worker.error
        worker.deleteLater()
        if not self._current(request):
            if isinstance(result, InstallerReceipt):
                discard_installer(result)
            if request is self._download:
                self._download = None
                self._close_progress()
                if request.identity == self._identity() and not self._closed:
                    self._status(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.finished.self'))
            if request is self._check:
                self._check = None
            self._buttons()
            return
        if phase in ("mirror_check", "sponsor_check"):
            self._check_result(request, phase, result)
        elif error:
            self._fail(request, error)
        elif phase == "address":
            self._address_ready(request, result)
        elif phase == "sponsor_catalog":
            self._sponsor_catalog_ready(request, result)
        elif phase == "sponsor_redeem":
            self._sponsor_redeem_ready(request, result)
        elif phase == "dispatch":
            self._status(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.finished.self_2'))
            self._log(request, "update.installer_launched", "更新安装程序已启动", source=request.source)
            self.begin_close()
            self._request_close()
        else:
            self._close_progress()
            self._pending_launch = request, result
            self._status(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.finished.self_3'))
            self._launch_timer.start()

    def _checked(self, request, payload):
        catalog = resolve_text_catalog(getattr(self, 'text_catalog', None))
        mirror_info = (payload or {}).get("mirror") or {}
        sponsor_info = (payload or {}).get("sponsor") or {}
        beta_eligible = bool((payload or {}).get("sponsor_beta_eligible"))
        sponsor_has_right = bool((payload or {}).get("sponsor_has_right"))
        sponsor_key_invalid = bool((payload or {}).get("sponsor_key_invalid"))

        beta = sponsor_info.get("beta") or (sponsor_info if sponsor_info.get("is_test") else {})
        stable = sponsor_info.get("stable") or (sponsor_info if not sponsor_info.get("is_test") else {})
        # 每个渠道仅考虑最高版；同版优先 Mirror，不从被忽略的正式版退到更早的测试版。
        prefs = self._load()
        winner = ignored = None
        formal = ("stable", mirror_info)
        if stable.get("newer") and (not mirror_info.get("newer") or is_newer_version(stable["latest"], mirror_info["latest"])):
            formal = ("sponsor_stable", stable)
        for channel, info in (formal, ("sponsor_beta", beta)):
            if not info.get("has_release") or not info.get("newer"):
                continue
            if channel == "sponsor_beta" and not beta_eligible:
                continue
            if channel == "sponsor_beta" and formal[1].get("newer") and not is_newer_version(info["latest"], formal[1]["latest"]):
                continue
            if not request.manual and not dialogs.should_show_startup_update(prefs, info):
                ignored = channel, info
                continue
            if winner is None or is_newer_version(info["latest"], winner[1]["latest"]):
                winner = channel, info
        if winner or ignored:
            channel, info = winner or ignored
            test = channel == "sponsor_beta"
            self._log(request, "update.check_succeeded", "更新检查完成", newer=True, channel=channel)
            key = "ui.settings.sponsor_beta.status_found" if test else "ui.settings.checked.self"
            self._status(catalog.render(key, value=info["latest"], APP_VERSION=APP_VERSION))
            if not winner:
                self._end(request)
                return
            target = dict(info, release_url=GITHUB_RELEASES_URL, has_download_right=sponsor_has_right)
            if not test and stable.get("latest") == info["latest"]:
                target["version_id"] = stable.get("version_id")
            self._pending_prompt = request, "sponsor_beta" if test else "stable", target
            self._show_pending()
            return

        if not mirror_info.get("has_release") and not sponsor_info.get("has_release"):
            self._fail(request, catalog.render('ui.settings.checked.self_2'))
            return

        self._log(request, "update.check_succeeded", "更新检查完成", newer=False)
        if request.manual and sponsor_key_invalid:
            self._status(catalog.render('ui.settings.wududev.key_invalid_status', APP_VERSION=f'{APP_VERSION}'))
            QMessageBox.information(
                self.parent(),
                catalog.render('settings.page.build_settings_page.check_update_btn'),
                plain_tooltip(catalog.render('ui.settings.wududev.key_invalid_dialog', APP_VERSION=f'{APP_VERSION}')),
            )
        else:
            self._status(catalog.render('ui.settings.checked.self_3', APP_VERSION=f'{APP_VERSION}'))
            if request.manual:
                QMessageBox.information(
                    self.parent(),
                    catalog.render('settings.page.build_settings_page.check_update_btn'),
                    plain_tooltip(catalog.render('ui.settings.checked.qmessagebox', APP_VERSION=f'{APP_VERSION}')),
                )
        self._end(request)

    def _show_pending(self):
        pending = self._pending_prompt
        if pending is None:
            return
        request, kind, info = pending
        if not self._current(request):
            self._pending_prompt = None
            return
        if (self.parent().findChild(QObject, "urgentShade") is not None
                or (not request.manual and QApplication.activeModalWidget() is not None)):
            self._prompt_timer.start()
            return
        self._pending_prompt = None
        values = dict(self._load())

        def track_dialog(dialog):
            self._active_update_dialog = dialog

        try:
            if kind == "sponsor_beta":
                result = dialogs.show_sponsor_beta_dialog(
                    self.parent(),
                    self._style(),
                    info,
                    APP_VERSION,
                    has_download_right=bool(info.get("has_download_right")),
                    start_sponsor_download=lambda: self.start_sponsor_download(target=info) if self._current(request) else None,
                    on_dialog_open=track_dialog,
                    text_catalog=getattr(self, 'text_catalog', None),
                )
            else:
                result = dialogs.show_update_dialog(
                    self.parent(),
                    self._style(),
                    info,
                    APP_VERSION,
                    show_group=self._show_group,
                    show_netdisk=self._show_netdisk,
                    start_download=lambda: self.start_download(target=info) if self._current(request) else None,
                    start_sponsor_download=(
                        (lambda: self.start_sponsor_download(target=info) if self._current(request) else None)
                        if self._sponsor_view is not None
                        else None
                    ),
                    on_dialog_open=track_dialog,
                    text_catalog=getattr(self, 'text_catalog', None),
                )
        finally:
            self._active_update_dialog = None
        # 弹窗运行嵌套事件循环；忽略版本/提醒偏好不得写进新账号，ABA 也已失效。
        if self._current(request) and result.get("changed"):
            for key in ("never_remind", "ignored_version"):
                if key in result:
                    values[key] = result[key]
            self._save(values)
        self._end(request)

    def _begin_installer_download(self, request: _Request, url: str, *, expected_sha256: str = "",
                                  expected_size: int | None = None):
        catalog = resolve_text_catalog(getattr(self, 'text_catalog', None))
        modal_parent = self._active_update_dialog or self.parent()
        progress = QProgressDialog(catalog.render('ui.settings.updates.downloading'), catalog.render('common.cancel'),
                                   0, 0, modal_parent)
        title_key = (
            'settings.page.build_settings_page.sponsor_download_btn'
            if request.source == "sponsor"
            else 'settings.page.build_settings_page.mirror_download_btn'
        )
        progress.setWindowTitle(catalog.render(title_key))
        # 更新说明弹窗保持打开时，进度框须置于最上层并可点击取消。
        progress.setWindowModality(
            Qt.ApplicationModal if self._active_update_dialog is not None else Qt.WindowModal
        )
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setMinimumDuration(0)
        self._progress_dialog = progress
        progress.canceled.connect(self.cancel_download)
        progress.show()
        self._status(catalog.render('ui.settings.address_ready.self'))
        self._spawn(request, "download", lambda worker: download_update_installer(
            url,
            cancel_check=request.cancelled.is_set,
            progress_callback=worker.progress.emit,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
        ))

    def _address_ready(self, request, info):
        if self._update_channel != "installer":
            self._status(self._portable_status())
            self._end(request)
            return
        latest, url = str((info or {}).get("latest") or ""), str((info or {}).get("url") or "")
        expected_sha256 = str((info or {}).get("artifact_sha256") or "").strip().lower()
        if not latest or not url or (request.target and latest != request.target["latest"]):
            self._fail(request, resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.address_ready.self_2'))
            return
        if is_newer_version(APP_VERSION, latest):
            accepted = dialogs._confirm_mirror_older_version_download(self.parent(), APP_VERSION, latest)
            if not self._current(request):
                return
            if not accepted:
                self._status(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.address_ready.self_3'))
                self._end(request)
                return
        self._begin_installer_download(request, url, expected_sha256=expected_sha256)

    def _sponsor_catalog_ready(self, request: _Request, info):
        if self._update_channel != "installer":
            self._status(self._portable_status())
            self._end(request)
            return
        catalog = resolve_text_catalog(getattr(self, 'text_catalog', None))
        if request.target and info and info.get("has_release"):
            test = bool(request.target.get("is_test"))
            info = info.get("beta" if test else "stable") or info
            uid = request.target.get("version_id")
            if (bool(info.get("is_test")) != test or info.get("latest") != request.target["latest"]
                    or (uid and uid != info.get("version_id"))):
                self._fail(request, catalog.render("ui.settings.wududev.err.version_not_found"))
                return
        version_id = str((info or {}).get("version_id") or "").strip()
        latest = str((info or {}).get("latest") or "").strip()
        if not (info and info.get("has_release") and version_id and latest):
            self._fail(request, str((info or {}).get("error") or catalog.render('ui.settings.wududev.err.version_not_found')))
            return
        if is_newer_version(APP_VERSION, latest):
            accepted = dialogs._confirm_mirror_older_version_download(self.parent(), APP_VERSION, latest)
            if not self._current(request):
                return
            if not accepted:
                self._status(catalog.render('ui.settings.address_ready.self_3'))
                self._end(request)
                return
        request.sponsor_version_id = version_id
        request.sponsor_version = latest
        request.sponsor_request_id = str(uuid.uuid4())
        self._status(catalog.render('ui.settings.wududev.redeeming'))
        self._spawn(request, "sponsor_redeem", lambda _worker: redeem_wududev_download(
            WUDUDEV_API_BASE,
            request.sponsor_key,
            request.sponsor_version_id,
            APP_VERSION,
            client_request_id=request.sponsor_request_id,
            use_version_credit=False,
            cancel_check=request.cancelled.is_set,
        ))

    def _sponsor_redeem_ready(self, request: _Request, result):
        if self._update_channel != "installer":
            self._status(self._portable_status())
            self._end(request)
            return
        catalog = resolve_text_catalog(getattr(self, 'text_catalog', None))
        if not result or not result.get("ok"):
            code = str((result or {}).get("code") or "")
            if code == "VERSION_CREDIT_CONFIRM" and not request.sponsor_credit_confirmed:
                accepted = dialogs._confirm_sponsor_version_credit_dialog(
                    self.parent(), request.sponsor_version or request.sponsor_version_id,
                )
                if not self._current(request):
                    return
                if not accepted:
                    self._status(catalog.render('ui.settings.wududev.credit_cancelled'))
                    self._end(request)
                    return
                request.sponsor_credit_confirmed = True
                self._status(catalog.render('ui.settings.wududev.redeeming'))
                self._spawn(request, "sponsor_redeem", lambda _worker: redeem_wududev_download(
                    WUDUDEV_API_BASE,
                    request.sponsor_key,
                    request.sponsor_version_id,
                    APP_VERSION,
                    client_request_id=request.sponsor_request_id,
                    use_version_credit=True,
                    cancel_check=request.cancelled.is_set,
                ))
                return
            self._fail(request, str((result or {}).get("error") or catalog.render('ui.settings.wududev.err.generic')))
            return
        self._begin_installer_download(
            request,
            str(result["url"]),
            expected_sha256=str(result.get("sha256") or ""),
            expected_size=int(result["size_bytes"]),
        )

    def _progress(self, request, downloaded, total):
        progress = self._progress_dialog
        if not self._current(request) or progress is None:
            return
        progress.setLabelText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.progress.progress', value=f'{downloaded / 1024 / 1024:.1f}'))
        if total:
            progress.setRange(0, 1000)
            progress.setValue(min(1000, int(downloaded * 1000 / total)))

    def _close_progress(self):
        progress, self._progress_dialog = self._progress_dialog, None
        if progress is not None:
            progress.blockSignals(True)  # 收尾关闭不再被解释为新的用户取消。
            progress.close()
            progress.deleteLater()

    def _end(self, request):
        if request is self._check:
            self._check = None
        if request is self._download:
            self._download = None
        self._buttons()

    def _fail(self, request, message):
        # 检查与下载可以并行；只回收失败请求自己拥有的下载取消入口。
        if request is self._download:
            self._close_progress()
        self._status(message)
        self._log(request, "update.check_failed" if request.kind == "check" else "update.download_failed",
                  "更新操作失败", source=request.source)
        if request.kind == "download":
            if request.source == "sponsor":
                dialogs._show_sponsor_download_error_dialog(self.parent(), message)
            else:
                dialogs._show_mirror_project_download_dialog(self.parent(), message)
        elif request.manual:
            QMessageBox.warning(self.parent(), resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.fail.qmessagebox'), message)
        self._end(request)

    def _dispatch(self):
        pending, self._pending_launch = self._pending_launch, None
        if pending is None:
            return
        request, receipt = pending
        if self._update_channel != "installer" or not self._current(request) or request.dispatched:
            discard_installer(receipt)
            return
        # 在 OS 边界前消耗权限。异常、超时、迟到槽均不复活同一次派发。
        request.dispatched = True

        def dispatch(_worker):
            try:
                # 最终逐块摘要与 OS 派发都在同一已拥有线程；UI 取消无需等待大文件读取。
                launch_installer(receipt, cancel_check=lambda: (
                    request.cancelled.is_set() or request.identity != self._identity()))
                return True
            except BaseException:
                discard_installer(receipt)
                raise

        self._spawn(request, "dispatch", dispatch)

    def cancel_download(self):
        request = self._download
        if request is None:
            return
        request.cancelled.set()
        self._launch_timer.stop()
        if self._pending_launch is not None:
            _, receipt = self._pending_launch
            self._pending_launch = None
            discard_installer(receipt)
        self._close_progress()
        self._status(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.cancel_download.self'))
        if not any(worker.request is request for worker in self._workers):
            self._end(request)

    def _close_active_update_dialog(self):
        dialog, self._active_update_dialog = self._active_update_dialog, None
        if dialog is not None:
            dialog.reject()

    def stop_for_account(self):
        for timer in (self._startup_timer, self._prompt_timer, self._launch_timer):
            timer.stop()
        self._startup_identity = self._pending_prompt = None
        for worker in self._workers:
            worker.request.cancelled.set()
        if self._check is not None:
            self._check.cancelled.set()
        self.cancel_download()
        self._close_active_update_dialog()
        self._check = self._download = None
        self._buttons()

    def _migrate_legacy_mirror_cdk_if_needed(self) -> None:
        if self._credentials is None:
            return
        settings = dict(self._load())
        legacy_cdk = str(settings.get("mirror_cdk") or "").strip()
        if legacy_cdk:
            self._credentials.migrate_legacy_mirror_cdk(legacy_cdk)
            settings["mirror_cdk"] = ""
            self._save(settings)

    def rebuild_account(self):
        # AppContext 已发布新 settings，再通知 lifecycle.rebuild；不读旧窗口缓存。
        if not self._closed and self._view is not None:
            self._migrate_legacy_mirror_cdk_if_needed()
            self._view[3].setText(self._read_credential("mirror_cdk"))
            if self._sponsor_view is not None and self._sponsor_view[1] is not None:
                self._sponsor_view[1].setText(self._read_credential("sponsor_key"))
            self._status(
                resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.settings.rebuild_account.self', APP_VERSION=f'{APP_VERSION}')
                if self._update_channel == "installer"
                else self._portable_status()
            )
            self._buttons()

    def begin_close(self):
        self._closed = True
        self.stop_for_account()
