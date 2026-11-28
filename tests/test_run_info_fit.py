"""Invented metadata at the Corrections inspector's natural laptop width."""
from types import SimpleNamespace

import pytest
from PySide6 import QtGui, QtWidgets

from rawtims_gui.run_info import RunInfoPanel


@pytest.mark.parametrize("window_size", [(1280, 800), (1440, 900)])
def test_metadata_wraps_without_changing_copy(window_size, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    filename = "SYNTHETIC_" + "workbook_segment_" * 14 + "DISTINCT_END.xlsx"
    folder = "/invented/" + "directory_segment_" * 18 + "/raw"
    meta = SimpleNamespace(sample_id="Invented sample", serial="Invented serial",
                           method="Invented method", analysis_start_raw="11/28/2026 12:34:56",
                           analysis_start=None, cycles_per_block=20, software="Invented codec",
                           extra={})
    run = SimpleNamespace(metadata=meta, blocks_measured=2, n_cycles=40,
                          raw=SimpleNamespace(name=filename, path="/invented/run.xlsx"),
                          reduction_parameters=SimpleNamespace(route="invented route"),
                          warnings=["Invented warning " * 100])
    monkeypatch.setattr("rawtims_gui.run_info.raw_folder", lambda _path: folder)
    panel = RunInfoPanel()
    # Use an ordinary inspector width inside the supported window, not an expanded dialog.
    window = QtWidgets.QWidget()
    window.resize(*window_size)
    layout = QtWidgets.QHBoxLayout(window)
    layout.addStretch(1)
    layout.addWidget(panel)
    panel.setFixedWidth(320)
    panel.update_run(SimpleNamespace(run=run, _history_view=lambda: []), "Invented method reason")
    window.show()
    app.processEvents()
    text = panel.text.toPlainText()
    assert filename in text and folder in text
    assert "Start: 11/28/2026 12:34:56" in text
    assert "Software: Invented codec" in text
    assert panel.text.isReadOnly()
    assert panel.text.horizontalScrollBar().maximum() == 0
    document = panel.text.document()
    for block in (document.find("Workbook:").block(), document.find("Acquisition folder:").block()):
        assert block.layout().lineCount() > 1
        for i in range(block.layout().lineCount()):
            line = block.layout().lineAt(i)
            assert line.naturalTextWidth() <= panel.text.viewport().width()
    assert panel.text.verticalScrollBar().maximum() > 0
    cursor = panel.text.textCursor()
    cursor.select(QtGui.QTextCursor.SelectionType.Document)
    panel.text.setTextCursor(cursor)
    panel.text.copy()
    assert app.clipboard().text() == text
    panel.update_run(None)
    assert panel.text.toPlainText() == "Open a run to see acquisition information."
    window.close()
