"""Legacy-only inspector detail on invented cycles; no acquisition files."""
import pytest
from PySide6 import QtWidgets
from test_tripoli_exact import analysis

from rawtims.analysis import replay
from rawtims_gui.inspector import StatsPanel


@pytest.mark.parametrize('detail_only', [False, True])
def test_exact_detail_only_for_imported_legacy_and_updates_with_selection(detail_only):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    panel = StatsPanel(detail_only=detail_only)
    a = analysis()
    panel.update_stats(a, None, a.keys)
    assert panel.tripoli_exact.isHidden()
    assert '3.1885212E-004' not in panel.detail.text()
    imported = replay(a.run, [{'op': 'set_setting', 'name': 'r18', 'old': a.settings.r18,
                               'new': a.settings.r18, 'label': 'Imported from Tripoli project SYNTHETIC.trip'}], strict=True)
    panel.update_stats(imported, None, imported.keys)
    assert not panel.tripoli_exact.isHidden()
    assert '3.1885212E-004' in panel.tripoli_exact.text()
    assert 'naive sums' in panel.tripoli_exact.toolTip()
    initial = panel.tripoli_exact.text()
    imported.toggle_cycles([0], imported.keys, include=False)
    panel.update_stats(imported, None, imported.keys)
    assert panel.tripoli_exact.text() != initial
    panel.update_stats(a, None, a.keys)
    assert panel.tripoli_exact.isHidden()
    panel.update_stats(None, None, [])
    assert panel.tripoli_exact.isHidden() and not panel.detail.text()
    panel.deleteLater()
    app.processEvents()
