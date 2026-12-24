"""Tripoli palette, shared decorations, marker fill and colour-vision audit."""
from pathlib import Path
import re
import runpy

import numpy as np
import pyqtgraph as pg
import pytest
from PySide6 import QtCore, QtWidgets
from reader_fixtures import B998
from test_review_window import app, window  # noqa: F401, fixtures for both layouts

from rawtims_gui.main import LEGEND, LEGEND_TIP
from rawtims_gui.plot_palette import PALETTES, plot_palette
from rawtims_gui.plots import plot_stats
from rawtims_gui.studio.theme import theme_color


audit = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/check_plot_colours.py'))['audit']

@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_tokens_complete_and_valid(theme):
    required = ('band2sigma', 'band1sigma', 'bandSE', 'mean', 'meanFrozen', 'included', 'pointHalo',
                'excluded', 'selection', 'blockSeparator', 'blockOff', 'blockSelecting', 'hoverGuide',
                'frame', 'preview', 'background', 'axisLine', 'axisText', 'invalid', 'text', 'muted')
    assert all(theme_color(getattr(PALETTES[theme], key)).isValid() for key in required)


def test_plot_sources_have_no_colour_literals():
    root = Path(__file__).resolve().parents[1]
    paths = [str(root / 'src/rawtims_gui' / name) for name in ('plots.py', 'review_layouts.py')]
    # Scan in Python so the guard also runs on hosts without ripgrep.
    pattern = re.compile(r'#[0-9a-fA-F]{3,8}\b|rgba?\(|QColor\(\s*\d|["\x27](red|blue|black|white|pink|yellow|green|grey|gray)["\x27]')
    matches = [f'{Path(path).name}:{number}: {line}' for path in paths
               for number, line in enumerate(Path(path).read_text().splitlines(), 1)
               if pattern.search(line)]
    assert not matches, '\n'.join(matches)
    for path in paths:
        assert 'plot_palette(' in Path(path).read_text()
    source = Path(paths[0]).read_text()
    assert not re.search(r'theme\.(plot_background|axis_line|axis_text|faint|text|muted)\b', source)


def test_colour_blind_contrast_and_fill_cue():
    result = audit()
    # Preserve each pre-refinement simulated contrast, not just a shared floor.
    baseline = {
        'light': {'protanopia': (3.285, 21, 6.392), 'deuteranopia': (6.568, 21, 3.197)},
        'dark': {'protanopia': (2.649, 14.777, 5.579), 'deuteranopia': (1.879, 14.880, 7.917)},
    }
    for name, theme in result.items():
        for simulation, vision in theme.items():
            state, included, excluded = baseline[name][simulation]
            assert vision['included_vs_excluded'] >= state
            assert vision['included_vs_background'] >= included
            assert vision['excluded_vs_background'] >= excluded
            assert vision['included_vs_halo'] == vision['included_vs_background']
            assert vision['excluded_vs_hollow_center'] == vision['excluded_vs_background']
    # The modest dark-mode state contrast is why hollow/filled is mandatory.
    assert result['dark']['deuteranopia']['included_vs_excluded'] < 3


def test_rare_actions_keep_text_and_full_names(window):
    for button, action in ((window.undo_button, window.undo_action),
                           (window.redo_button, window.redo_action),
                           (window.reset_button, window.reset_analysis_action)):
        if window.layout_name == 'wall' and button in (window.undo_button, window.redo_button):
            assert button.toolButtonStyle() == QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly
            assert button.isEnabled() == action.isEnabled()
            assert not button.text()
            assert button.accessibleName() == action.text().replace('&', '')
            assert button.accessibleName() in button.toolTip()
            continue
        assert button.toolButtonStyle() == QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly
        assert button.accessibleName() == action.text().replace('&', '')
        assert button.toolTip() == action.toolTip()
    assert [b.accessibleName() for b in window.mode_buttons.values()] == ['Ratios', 'Intensities', 'Table', 'Distributions']


@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_plot_semantics_on_both_layouts(window, theme):
    window.set_theme(theme)
    window.open_paths([str(B998)], synchronous=True)
    a = window.analysis
    rejected = np.flatnonzero(np.isin(a.run.cycle, [22, 23, 24])).tolist()
    window.request_toggle('206/204 D', rejected)
    off_rows = np.flatnonzero(a.run.block == 4)
    window.request_block_toggle('206/204 D', int(off_rows[0]))
    if hasattr(window.plot_wall, "refresh_diagnostics"):
        window.plot_wall.refresh_diagnostics()
    palette = plot_palette()
    for p in window.plot_wall.plots:
        assert p.backgroundBrush().color() == theme_color(palette.background)
        for name in ('left', 'bottom'):
            axis = p.getPlotItem().getAxis(name)
            assert axis.pen().color() == theme_color(palette.axisLine)
            assert axis.textPen().color() == theme_color(palette.axisText)
        for row in (rejected if p.key in a.group_keys else []) + off_rows.tolist():
            assert p.points.data['symbol'][row] == 's'
            assert p.points.data['brush'][row].style() == QtCore.Qt.BrushStyle.SolidPattern
            assert p.points.data['brush'][row].color() == theme_color(palette.background)
            assert p.points.data['pen'][row].color() == theme_color(palette.excluded)
        assert p.points.data['symbol'][0] == 's'
        assert p.points.data['brush'][0].color() == theme_color(palette.included)
        assert p.points.data['brush'][0].style() == QtCore.Qt.BrushStyle.SolidPattern
        assert p.pinned_points.opts['pen'].color() == theme_color(palette.excluded)
        regions = [d for d in p._decorations if isinstance(d, pg.LinearRegionItem)]
        off = [d for d in regions if d.orientation == 'vertical']
        assert len(off) == 1
        assert off[0].getRegion() == (float(a.run.cycle[off_rows].min()) - .5,
                                      float(a.run.cycle[off_rows].max()) + .5)
        assert off[0].brush.color() == theme_color(palette.blockOff)
        bands = [d for d in regions if d.orientation == 'horizontal']
        assert [d.brush.color() for d in bands] == [theme_color(c) for c in
            (palette.band2sigma, palette.band1sigma, palette.bandSE)]
        mean = next(d for d in p._decorations if isinstance(d, pg.InfiniteLine) and d.angle == 0)
        assert mean.pen.color() == theme_color(palette.mean) and mean.pen.widthF() == 1
        assert max(d.zValue() for d in bands) < off[0].zValue() < mean.zValue()
        stats = plot_stats(a, window.plot_wall.state.mapping, p.key)
        # Plot may be geometric (exp bounds) or arithmetic.
        expected = np.array([stats.center - stats.se, stats.center + stats.se])
        if stats.mode == 'geometric' and not p._log:
            expected = np.exp(expected)
        np.testing.assert_allclose(bands[-1].getRegion(), expected)
        separators = [d for d in p._decorations if isinstance(d, pg.InfiniteLine) and d.angle == 90]
        assert len(separators) == len(a.blocks) - 1
        assert all(d.pen.style() == QtCore.Qt.PenStyle.DashDotLine and
                   d.pen.color() == theme_color(palette.blockSeparator) for d in separators)
    if window.layout_name == 'wall':
        assert palette.blockOff in window.block_header.cells[4].styleSheet()
    assert '2SE' not in LEGEND + LEGEND_TIP
    assert re.search(r'\bSE\b', LEGEND)


def test_hover_guide_propagates_and_clears_on_both_layouts(window):
    window.open_paths([str(B998)], synchronous=True)
    for _ in range(5):
        QtWidgets.QApplication.processEvents()
    p = window.plot_wall.plots[0]
    scene = p.view_box.mapViewToScene(p.point_of(30))
    p.scene().sigMouseMoved.emit(scene)
    for card in window.plot_wall.plots:
        assert card.hover_guide.isVisible()
        assert card.hover_guide.value() == a_cycle(window, 30)
        assert card.hover_guide.pen.color() == theme_color(plot_palette().hoverGuide)
    p.scene().sigMouseMoved.emit(QtCore.QPointF(-100, -100))
    assert all(not card.hover_guide.isVisible() for card in window.plot_wall.plots)


def a_cycle(window, row):
    return float(window.analysis.run.cycle[row])


def test_cycle_range_includes_missing_endpoints(window):
    from dataclasses import replace
    from rawtims.analysis import Analysis
    from rawtims_gui.plots import PlotState
    window.open_paths([str(B998)], synchronous=True)
    original = window.analysis.run
    values = original.values.copy()
    column = original.keys.index(window.plotted_keys()[0])
    values[[0, -1], column] = np.nan
    analysis = Analysis(replace(original, values=values))
    state = PlotState(analysis, window.plot_wall.state.mapping, False, frozenset())
    window.plot_wall.refresh(state, rebuild=True)
    for _ in range(5):
        QtWidgets.QApplication.processEvents()
    expected = [float(original.cycle.min()) - .5, float(original.cycle.max()) + .5]
    assert window.plot_wall.plots[0].rows_shown.size == original.n_cycles - 2
    assert all(np.allclose(p.view_box.viewRange()[0], expected) for p in window.plot_wall.plots)
