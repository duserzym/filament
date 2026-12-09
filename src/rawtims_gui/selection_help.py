"""Non-modal selection explanations and shared navigation for local help links."""
from functools import wraps

from PySide6 import QtCore, QtGui, QtWidgets

from rawtims_gui.help_texts import help_markdown


HELP_TITLE = "Why can't I pick cycles separately?"


def open_help_link(parent, url: QtCore.QUrl) -> None:
    target = url.toString()
    if target == 'guide:shared-cycle-selection':
        from rawtims_gui.user_guide import show_user_guide
        show_user_guide(parent.window(), heading='Shared cycle selection')
    elif target == 'help:shared-selection':
        show_selection_help(parent.window())
    elif url.scheme().lower() == 'https':
        QtGui.QDesktopServices.openUrl(url)


def _text_dialog(parent, title, markdown, *, name, size):
    # Reuse one window per purpose; closing hides it so repeated clicks stay cheap.
    dialog = getattr(parent, name, None)
    if dialog is None:
        dialog = QtWidgets.QDialog(parent)
        dialog.setObjectName(name)
        dialog.setWindowTitle(title)
        layout = QtWidgets.QVBoxLayout(dialog)
        browser = QtWidgets.QTextBrowser(dialog)
        browser.setObjectName('SelectionHelpText')
        browser.setAccessibleName(title)
        browser.setOpenLinks(False)
        browser.setOpenExternalLinks(False)
        browser.anchorClicked.connect(lambda url: open_help_link(parent, url))
        layout.addWidget(browser)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.close)
        layout.addWidget(buttons)
        setattr(parent, name, dialog)
    browser = dialog.findChild(QtWidgets.QTextBrowser)
    browser.setMarkdown(markdown)
    browser.moveCursor(QtGui.QTextCursor.MoveOperation.Start)
    available = parent.screen().availableGeometry()
    dialog.resize(min(size[0], available.width() - 48), min(size[1], available.height() - 80))
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog


def show_selection_help(parent):
    return _text_dialog(parent, HELP_TITLE, help_markdown('shared-selection'),
                        name='selection_help_dialog', size=(660, 500))


def show_selection_blocked(parent, reason):
    dialog = _text_dialog(parent, 'Selection protected', help_markdown('selection-blocked'),
                          name='selection_blocked_dialog', size=(560, 340))
    browser = dialog.findChild(QtWidgets.QTextBrowser)
    set_blocked_text(browser, reason)
    return dialog


def set_blocked_text(browser, reason):
    browser.setMarkdown(help_markdown('selection-blocked'))
    # Insert engine text as plain text so paths and punctuation cannot become links/HTML.
    cursor = QtGui.QTextCursor(browser.document())
    cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
    cursor.insertBlock()
    cursor.insertBlock()
    cursor.insertText(str(reason), QtGui.QTextCharFormat())
    if 'href="help:shared-selection"' not in browser.toHtml():
        cursor.insertBlock()
        cursor.insertBlock()
        cursor.insertHtml('<a href="help:shared-selection">Why?</a>')


def help_button(parent, callback=None):
    button = QtWidgets.QToolButton(parent)
    button.setText('ⓘ')
    button.setObjectName('SharedSelectionHelp')
    button.setAccessibleName(HELP_TITLE)
    button.setToolTip(HELP_TITLE)
    button.setProperty('quietIcon', True)
    button.setFixedSize(24, 24)
    button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(callback or (lambda: show_selection_help(parent.window())))
    return button


def selection_refusal(error) -> bool:
    """Recognize existing engine refusals without changing public exceptions/messages."""
    text = str(error)
    return (text.startswith(('Strict group selection cannot be split.', 'Frozen legacy reduction:',
                             'Selection would leave ', 'Unify selection would leave '))
            or 'per-ratio selection (legacy)' in text)


def selection_guard(method):
    """Protect GUI entry points whose engine operation can refuse before a refresh."""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except ValueError as error:
            if not selection_refusal(error):
                raise
            self.statusBar().showMessage(str(error), 8000)
            show_selection_blocked(self, error)
    return guarded
