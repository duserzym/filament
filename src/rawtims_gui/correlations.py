"""Live empirical correlations; independent of the completeness of a contract row."""
import math

from PySide6 import QtCore, QtGui, QtWidgets


def number(value):
    return f'{value:+.2f}' if value is not None and math.isfinite(value) else '—'


class _CorrelationSurface(QtWidgets.QWidget):
    """Fixed geometry and native text painting: no rich-text relayout on edits."""
    def __init__(self, kind):
        super().__init__()
        self.kind, self.rows, self.data, self.shown = kind, [], None, []
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Ignored)
        self.setAccessibleName('Empirical ratio summary' if kind == 'summary' else 'Measured correlation matrix')
        self.pixels = 11

    def paintEvent(self, event):
        if self.data is None:
            return
        p = QtGui.QPainter(self)
        p.setPen(self.palette().color(QtGui.QPalette.ColorRole.WindowText))
        font = QtGui.QFont(self.font())
        font.setPixelSize(self.pixels)
        p.setFont(font)
        h = p.fontMetrics().height() + (1 if self.pixels > 9 else 0)
        def draw(text, x, row, width, *, bold=False, right=False):
            font.setBold(bold)
            p.setFont(font)
            align = QtCore.Qt.AlignmentFlag.AlignRight if right else QtCore.Qt.AlignmentFlag.AlignLeft
            p.drawText(QtCore.QRectF(x, row*h, max(0, width-4), h),
                       align | QtCore.Qt.AlignmentFlag.AlignVCenter, str(text))
        if self.kind == 'summary':
            draw('Ratio summary · empirical', 0, 0, self.width(), bold=True)
            width = min(self.width(), 440)
            positions = [0, .28*width, .60*width, .87*width, width]
            for col, text in enumerate(('Ratio', 'Mean', '2SE', 'n')):
                draw(text, positions[col], 1, positions[col+1]-positions[col], bold=True, right=col>0)
            for row, values in enumerate(self.rows, 2):
                for col, value in enumerate(values):
                    draw(value, positions[col], row, positions[col+1]-positions[col], right=col>0)
        else:
            draw('Measured rho · ● strict group · ○ loose', 0, 0, self.width(), bold=True)
            keys = self.data['keys']
            width = min(66, self.width()/(len(self.shown)+1))
            short = lambda key: key.split(' ')[0]
            for col, i in enumerate(self.shown, 1):
                draw(short(keys[i]), col*width, 1, width, bold=True, right=True)
            for row, i in enumerate(self.shown, 2):
                draw(short(keys[i]), 0, row, width, bold=True)
                for col, j in enumerate(self.shown, 1):
                    mark = '*' if self.data['mismatch'][i,j] else ''
                    draw(number(self.data['rho'][i,j])+mark, col*width, row, width, right=True)
            note = ('* mismatch · overlap rho; mean covariance approximate'
                    if self.data['mismatch'].any() else 'Common kept cycles · hover for pair overlap n')
            draw(note, 0, len(self.shown)+2, self.width())


class CorrelationPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('LiveCorrelations')
        self.setFixedHeight(148)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(6, 2, 6, 2)
        self.summary = _CorrelationSurface('summary')
        self.matrix = _CorrelationSurface('matrix')
        layout.addWidget(self.summary, 1)
        layout.addWidget(self.matrix, 1)
        self.hide()

    def fit_height(self, height):
        compact = height < 800
        self.setFixedHeight(120 if compact else 148)
        for widget in (self.summary, self.matrix):
            widget.pixels = 9 if compact else 11
            widget.update()

    def refresh(self, analysis):
        self.setVisible(analysis is not None and bool(analysis.ratio_keys))
        if analysis is None:
            return
        data = analysis.correlation_matrix()
        keys = data['keys']
        shown = list(range(min(7, len(keys))))
        rows = []
        for i in shown:
            stats = analysis.stats(keys[i])
            if analysis.mapping is not None:
                from rawtims.mapping import ratio_stats
                direct = next((m for m in analysis.mapping.ratios.values() if m.key == keys[i] and not m.inverted), None)
                if direct is not None:
                    stats = ratio_stats(analysis, direct)
            badge = '●' if keys[i] in analysis.group_keys else '○'
            fmt = lambda value, spec: format(value, spec) if math.isfinite(value) else '—'
            rows.append((badge+' '+keys[i].split(' ')[0], fmt(stats.mean, '.6g'), fmt(2*stats.se, '.3g'), str(stats.n_used)))
        self.summary.rows = rows
        for widget in (self.summary, self.matrix):
            widget.data, widget.shown = data, shown
            widget.update()
        self.summary.setAccessibleDescription('\n'.join(' · '.join(row) for row in rows))
        overlaps = '\n'.join(f'{a} ↔ {b}: rho={number(data["rho"][i,j])}, n={data["n"][i]}/{data["n"][j]}, overlap n={data["overlap"][i,j]}'
                            for i,a in enumerate(keys) for j,b in enumerate(keys) if j>i)
        self.matrix.setToolTip(overlaps)
        self.matrix.setAccessibleDescription(overlaps)


def focused_correlations(analysis, key):
    data = analysis.correlation_matrix()
    if key not in data['keys']:
        return 'Measured correlations unavailable for this function.'
    i = data['keys'].index(key)
    lines = ['Measured / empirical rho · kept-cycle overlap']
    for j, other in enumerate(data['keys']):
        if j == i:
            continue
        group = 'strict' if other in analysis.group_keys else 'loose'
        note = ' · mismatch; approximate mean covariance' if data['mismatch'][i,j] else ''
        lines.append(f'{other} ({group}): {number(data["rho"][i,j])} · n {data["n"][i]}/{data["n"][j]}, overlap {data["overlap"][i,j]}{note}')
    return '\n'.join(lines)


def unify_dialog(parent, analysis):
    preview = analysis.unify_preview()
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle('Unify selection · new reduction version')
    dialog.resize(820, 600)
    layout = QtWidgets.QVBoxLayout(dialog)
    label = QtWidgets.QLabel('Frozen legacy parent is preserved. A new version rejects the union within the strict group; loose selections are retained.')
    label.setWordWrap(True)
    layout.addWidget(label)
    text = QtWidgets.QPlainTextEdit()
    text.setReadOnly(True)
    fmt = lambda value: '—' if value is None else f'{value:.8g}'
    rho_fmt = lambda value: '—' if value is None else f'{value:+.6f}'
    lines = ['Before → after · measured means and 2SE']
    for key, before in preview['before']['ratios'].items():
        after = preview['after']['ratios'][key]
        lines.append(f'{key}: n {before["n"]} → {after["n"]}; mean {fmt(before["mean"])} → {fmt(after["mean"])}; 2SE {fmt(before["2SE"])} → {fmt(after["2SE"])}')
        lines.append('  Newly rejected row positions: '+str(preview['newly_rejected_rows'][key]))
    keys = preview['before']['rho_keys']
    lines.append('\nEmpirical rho · before → after')
    for i, key in enumerate(keys):
        for j in range(i+1,len(keys)):
            lines.append(f'{key} | {keys[j]}: {rho_fmt(preview["before"]["rho"][i][j])} → {rho_fmt(preview["after"]["rho"][i][j])}')
    text.setPlainText('\n'.join(lines))
    layout.addWidget(text)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
    create = buttons.addButton('Create unified version', QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
    create.clicked.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return dialog
