"""App-local version/update presentation around the shared update pathway."""

from PySide6 import QtCore, QtGui, QtWidgets

from rawtims_gui.labupdate.qt import NotesLabel, release_notes_url
from rawtims_gui.labupdate.qt import CheckUpdatesButton as SharedCheckUpdatesButton
from rawtims_gui.labupdate.state import button_view


class HeaderAccountControls(QtWidgets.QWidget):
    """Give version controls their full width and elide the shared account pill."""

    def __init__(self, version, account):
        super().__init__()
        self.version, self.account = version, account
        row = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.Direction.LeftToRight, self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(version)
        row.addWidget(account, 1, QtCore.Qt.AlignmentFlag.AlignRight)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
        account.installEventFilter(self)

    def sync_account_palette(self):
        # QSS's transparent tool-button surface otherwise becomes a black,
        # zero-alpha Window role, misleading the shared button's contrast check.
        palette = QtWidgets.QApplication.palette()
        if self.account.palette().color(QtGui.QPalette.ColorRole.Window) != palette.color(QtGui.QPalette.ColorRole.Window):
            self.account.setPalette(palette)

    def eventFilter(self, watched, event):
        if watched is self.account and event.type() in (
            QtCore.QEvent.Type.PaletteChange, QtCore.QEvent.Type.ApplicationPaletteChange,
            QtCore.QEvent.Type.StyleChange, QtCore.QEvent.Type.ParentChange, QtCore.QEvent.Type.Show,
        ):
            QtCore.QTimer.singleShot(0, self, self.sync_account_palette)
        return super().eventFilter(watched, event)

    def sizeHint(self):
        row = self.layout()
        account, version = self.account.sizeHint(), self.version.size()
        if row.direction() == QtWidgets.QBoxLayout.Direction.TopToBottom:
            return QtCore.QSize(max(account.width(), version.width()),
                                account.height() + version.height() + row.spacing())
        # Reserve the shared pill's widest label, including before an uncached
        # checking state resolves, so the version never shifts on sign-in.
        return QtCore.QSize(max(207, account.width()) + version.width() + row.spacing(),
                            max(account.height(), version.height()))

    def minimumSizeHint(self):
        hint = self.sizeHint()
        return QtCore.QSize(self.version.width(), hint.height())

    def fit_account(self):
        row = self.layout()
        compact = row.direction() == QtWidgets.QBoxLayout.Direction.TopToBottom
        available = self.width() if compact else self.width() - self.version.width() - row.spacing()
        self.account.setMaximumWidth(max(0, available))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_account()

    def event(self, event):
        result = super().event(event)
        if event.type() == QtCore.QEvent.Type.LayoutRequest:
            self.fit_account()
        return result


class CheckUpdatesButton(SharedCheckUpdatesButton):
    """One version-and-arrows control, retaining the shared actions and states."""

    def __init__(self, updater, open_settings=None, parent=None):
        self._dialog = None
        self._compact = False
        super().__init__(updater, open_settings or self.open_dialog, parent)

    def set_compact(self, compact):
        self._compact = compact
        self._changed(self.updater.state)

    def _changed(self, state):
        super()._changed(state)
        self.setText(f"v{self.updater.version.removeprefix('v')}")
        # Only the running version and font affect geometry, never update state.
        self.setFixedSize(26 if self._compact else self.fontMetrics().horizontalAdvance(self.text()) + 38,
                          28)
        action = "Open update actions"
        if state.status in {"idle", "none", "error", "unsupported"}:
            action = "Check for updates and open update actions"
        view = button_view(state, self.updater.version, self.updater.auto_download)
        self.setToolTip(f"{self.text()} · {action} · {view.text}")

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.FontChange and hasattr(self, "updater"):
            self._changed(self.updater.state)

    def paintEvent(self, event):
        # Keep the host tool-button surface, hover and keyboard-focus styling.
        option = QtWidgets.QStyleOptionToolButton()
        self.initStyleOption(option)
        option.text = ""
        painter = QtWidgets.QStylePainter(self)
        painter.drawComplexControl(QtWidgets.QStyle.ComplexControl.CC_ToolButton, option)
        painter.setPen(self.palette().color(QtGui.QPalette.ColorRole.ButtonText))
        if not self._compact:
            painter.drawText(QtCore.QRect(7, 0, self.width() - 32, self.height()),
                             QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
                             self.text())
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.save()
        painter.translate(self.width() - 13, self.height() / 2)
        painter.rotate(self._angle)
        painter.setPen(QtGui.QPen(self.palette().color(QtGui.QPalette.ColorRole.ButtonText), 1.6,
                                  QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap))
        for rotation in (0, 180):
            painter.save()
            painter.rotate(rotation)
            painter.drawArc(QtCore.QRectF(-6, -6, 12, 12), 20 * 16, 140 * 16)
            painter.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(-7, -5), QtCore.QPointF(-5.6, -2), QtCore.QPointF(-2.5, -3.5)]))
            painter.restore()
        painter.restore()
        if self.property("badge"):
            painter.setPen(QtGui.QPen(self.palette().color(QtGui.QPalette.ColorRole.Window), 1.2))
            painter.setBrush(self.palette().brush(QtGui.QPalette.ColorRole.Highlight))
            painter.drawEllipse(QtCore.QPointF(self.width() - 4, 4), 3, 3)
        painter.end()

    def open_dialog(self, manual=False):
        self.popover.hide()
        if self._dialog is None:
            self._dialog = UpdatesDialog(self.updater, self.window())
        self._dialog.show()
        self._dialog.raise_()
        self._dialog.activateWindow()
        if manual:
            self.updater.check(manual=True)
        return self._dialog


class UpdatesDialog(QtWidgets.QDialog):
    """Latest stable status, brief release notes and download preference."""

    def __init__(self, updater, parent=None):
        super().__init__(parent)
        self.updater = updater
        self.setObjectName("UpdatesDialog")
        self.setWindowTitle("Update settings")
        self.resize(470, 340)
        self.setStyleSheet("QDialog#UpdatesDialog { background: palette(window); color: palette(window-text); }")
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel(f"{updater.config.app_name} v{updater.version}")
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        layout.addWidget(heading)
        self.status = QtWidgets.QLabel()
        self.details = QtWidgets.QLabel()
        for label in (self.status, self.details):
            label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        self.notes = NotesLabel()
        layout.addWidget(self.notes)
        self.notes_link = QtWidgets.QLabel('<a href="release">Release notes</a>')
        self.notes_link.linkActivated.connect(lambda _: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl(release_notes_url(updater))))
        layout.addWidget(self.notes_link)
        row = QtWidgets.QHBoxLayout()
        self.check_button = QtWidgets.QPushButton("Check now")
        self.check_button.clicked.connect(lambda: updater.check(manual=True))
        self.action = QtWidgets.QPushButton()
        self.action.clicked.connect(self._act)
        row.addWidget(self.check_button)
        row.addWidget(self.action)
        row.addStretch()
        layout.addLayout(row)
        self.auto_checkbox = QtWidgets.QCheckBox("Download updates automatically")
        self.auto_checkbox.setChecked(updater.auto_download)
        self.auto_checkbox.toggled.connect(updater.set_auto_download)
        layout.addWidget(self.auto_checkbox)
        self.last_check = QtWidgets.QLabel()
        self.last_check.setWordWrap(True)
        layout.addWidget(self.last_check)
        layout.addStretch()
        updater.stateChanged.connect(self._changed)
        self._changed(updater.state)

    def _changed(self, state):
        view = button_view(state, self.updater.version, self.updater.auto_download)
        self.status.setText(view.text)
        raw = " ".join(state.message.split())
        self.details.setText("Details: " + (raw[:119] + "…" if len(raw) > 120 else raw))
        self.details.setVisible(state.status == "error" and bool(raw))
        self.notes.setText(getattr(state.info, "notes", "") if state.status in {"available", "ready"} else "")
        self.notes.setVisible(bool(self.notes.text()))
        self.notes_link.setVisible(state.status in {"available", "ready"})
        self.check_button.setEnabled(not view.busy)
        self.action.setVisible(view.action is not None)
        self.action.setText({"download": "Download", "restart": "Restart to update", "page": "Download page"}.get(view.action, ""))
        self.auto_checkbox.blockSignals(True)
        self.auto_checkbox.setChecked(self.updater.auto_download)
        self.auto_checkbox.blockSignals(False)
        value = self.updater.prefs.value("updates/last_check", "", type=str)
        date = QtCore.QDateTime.fromString(value, QtCore.Qt.DateFormat.ISODate)
        last = date.toLocalTime().toString("HH:mm") if date.isValid() else "Never"
        self.last_check.setText(f"Last check: {last}")

    def _act(self):
        action = button_view(self.updater.state, self.updater.version, self.updater.auto_download).action
        if action == "download":
            self.updater.download()
        elif action == "restart":
            self.updater.install()
        elif action == "page":
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(self.updater.config.download_page))
