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
    area = QtCore.QRect(QtCore.QPoint(), wall.viewport().size())
    widgets = [widget for c in visible for widget in (c.plot.viewport(), c.distribution_row)
               if area.intersects(QtCore.QRect(widget.mapTo(wall.viewport(), QtCore.QPoint()), widget.size()))]
    evidence_widgets = [w.correlation_panel.summary, w.correlation_panel.matrix]
    for widget in widgets + evidence_widgets:
        widget.installEventFilter(observer)
    samples, turns, edits = [], [], []
    started = 0
    def presented():
        assert paints.issuperset(id(widget) for widget in widgets)
        samples.append((time.perf_counter()-started)*1000)
    wall.framePresented.connect(presented)
    try:
        # Include interior cycles and obvious outliers, with a quiet phase between
        # single edits. Apply still shares the same union in every ratio.
        for row in (0, 30, 65, 110, 141, 206, 20, 90)*5:
            paints.clear()
            started = time.perf_counter()
            w.request_toggle(a.run.keys[0], [row])
            edits.append((time.perf_counter()-started)*1000)
            app.processEvents()
            turns.append((time.perf_counter()-started)*1000)
            assert paints.issuperset(id(widget) for widget in evidence_widgets)
            QtTest.QTest.qWait(100)
        assert len(samples) == 40
        warm_p95 = statistics.quantiles(turns[1:], n=20, method="inclusive")[18]
        wall_p95 = statistics.quantiles(samples[1:], n=20, method="inclusive")[18]
        output = os.environ.get('FILAMENT_DISTRIBUTION_TIMINGS')
        if output:
            Path(output).write_text(json.dumps({'cycles': 228, 'ratios': 6, 'size': [1512, 982], 'expanded': True,
                'method': 'edit start to completed synchronous visible scatter and row paints; 40 edits including outliers, 100 ms quiet between edits',
                'wall_frame_ms': {'median': statistics.median(samples), 'warm_p95': wall_p95, 'max': max(samples), 'samples': samples},
                'synchronous_edit_turn_ms': {'median': statistics.median(edits), 'p95': statistics.quantiles(edits, n=20, method='inclusive')[18], 'max': max(edits), 'samples': edits},
                'complete_gui_turn_ms': {'cold': turns[0], 'median': statistics.median(turns), 'max': max(turns), 'samples': turns, 'warm_median': statistics.median(turns[1:]), 'warm_p95': warm_p95}}, indent=2)+'\n')
        # Shared hosted CPUs do not provide a stable frame-time benchmark.
        # Every edit, paint assertion and deferred-card check still runs there.
        if os.environ.get('GITHUB_ACTIONS') != 'true':
            assert wall_p95 < 1000/60, f'wall warm p95={wall_p95:.2f} ms median={statistics.median(samples):.2f} ms max={max(samples):.2f} ms; complete turns={turns}'
            assert warm_p95 < 23, f"warm complete-turn p95={warm_p95:.2f} ms; turns={turns}"
        # A deferred card must be current before its first visible paint.
        wall.verticalScrollBar().setValue(wall.verticalScrollBar().maximum())
        app.processEvents()
        for c in wall.cards:
            if wall.in_view(c):
                assert c._pending_state is None
                assert c.distribution_row.result.run.n == (220 if c.plot.key in a.group_keys else 228)
    finally:
        w.unsaved_prompt = lambda _: 'discard'
        w.close()
        w.deleteLater()
        app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
