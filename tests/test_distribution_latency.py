"""Isolated wall-paint latency, with a paint-event boundary rather than update()."""
import json
import os
import statistics
import time
from pathlib import Path

import pytest
from PySide6 import QtCore, QtTest
from synthetic_distributions import install

from rawtims_gui import main as gui
from rawtims_gui.studio.theme import build_application

pytestmark = pytest.mark.isolated


def test_expanded_six_ratio_wall_paints_in_one_frame(tmp_path, monkeypatch):
    app = build_application(['distribution-latency'], theme_mode='light')
    settings = QtCore.QSettings(str(tmp_path/'latency.ini'), QtCore.QSettings.Format.IniFormat)
    monkeypatch.setattr(gui, 'app_settings', lambda: settings)
    w = gui.MainWindow(restore_geometry=False)
    w.resize(1512, 982)
    w.show()
    a = install(w, n=228)
    QtTest.QTest.qWait(120)
    wall = w.plot_wall
    assert len(wall.cards) == 6 and all(c.row_button.isChecked() for c in wall.cards)
    paints = set()
    class Paints(QtCore.QObject):
        def eventFilter(self, obj, event):
            if event.type() == QtCore.QEvent.Type.Paint:
                paints.add(id(obj))
            return False
    observer = Paints(w)
    visible = [c for c in wall.cards if wall.in_view(c)]
    widgets = [widget for c in visible for widget in (c.plot.viewport(), c.distribution_row)]
    for widget in widgets:
        widget.installEventFilter(observer)
    samples, turns = [], []
    started = 0
    def presented():
        assert paints.issuperset(id(widget) for widget in widgets)
        samples.append((time.perf_counter()-started)*1000)
    wall.framePresented.connect(presented)
    try:
        # Include interior cycles and obvious outliers, with a quiet phase between
        # single edits. Apply still shares the same union in every ratio.
        for row in (0, 30, 65, 110, 141, 206, 20, 90):
            paints.clear()
            started = time.perf_counter()
            w.request_toggle(a.run.keys[0], [row])
            app.processEvents()
            turns.append((time.perf_counter()-started)*1000)
            QtTest.QTest.qWait(100)
        assert len(samples) == 8
        output = os.environ.get('FILAMENT_DISTRIBUTION_TIMINGS')
        if output:
            Path(output).write_text(json.dumps({'cycles': 228, 'ratios': 6, 'size': [1512, 982], 'expanded': True,
                'method': 'edit start to completed synchronous visible scatter and row paints; eight edits including outliers, 100 ms quiet between edits',
                'wall_frame_ms': {'median': statistics.median(samples), 'max': max(samples), 'samples': samples},
                'complete_gui_turn_ms': {'median': statistics.median(turns), 'max': max(turns), 'samples': turns}}, indent=2)+'\n')
        assert max(samples) < 1000/60, f'wall median={statistics.median(samples):.2f} ms max={max(samples):.2f} ms; complete turns={turns}'
        # A deferred card must be current before its first visible paint.
        wall.verticalScrollBar().setValue(wall.verticalScrollBar().maximum())
        app.processEvents()
        for c in wall.cards:
            if wall.in_view(c):
                assert c._pending_state is None
                assert c.distribution_row.result.run.n == 220
    finally:
        w.unsaved_prompt = lambda _: 'discard'
        w.close()
        w.deleteLater()
        app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
