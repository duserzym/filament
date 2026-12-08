"""Tripoli plot semantics, separate from the vendored application chrome.

CSS rgba values are consumed by theme_color for painters and by Qt stylesheets.
See docs/plot-colours.md for provenance and deliberate accessibility deviations.
"""
from dataclasses import dataclass

from rawtims_gui.studio.theme import ThemeSpec, active_theme


@dataclass(frozen=True)
class PlotPalette:
    band2sigma: str
    band1sigma: str
    bandSE: str
    mean: str
    meanFrozen: str
    included: str
    pointHalo: str
    excluded: str
    selection: str
    blockSeparator: str
    blockOff: str
    blockSelecting: str
    hoverGuide: str
    frame: str
    preview: str
    background: str
    axisLine: str
    axisText: str
    invalid: str
    text: str
    muted: str
    expectedNormal: str
    expectedNormalSoft: str
    expectedNormalBorder: str
    expectedBand2sigma: str
    expectedBand1sigma: str
    previewSoft: str
    previewBorder: str
    ok: str
    okSoft: str
    okBorder: str
    kdeStroke: str
    kdeFill: str
    histFill: str
    histBorder: str
    chipBg: str
    surfaceSubtle: str


PALETTES = {
    'light': PlotPalette(
        band2sigma='#FFC0CB', band1sigma='#FFFACD', bandSE='#90EE90',
        mean='#0000FF', meanFrozen='#FF0000', included='#000000', pointHalo='#FFFFFF',
        excluded='#FF0000', selection='#FF0000', blockSeparator='#808080',
        blockOff='rgba(255,228,225,0.60)', blockSelecting='rgba(255,228,225,0.60)',
        hoverGuide='rgba(125,136,153,0.30)', frame='#000000', preview='#a96800',
        background='#FFFFFF', axisLine='#e6e9ef', axisText='#556172',
        invalid='#7d8899', text='#17202e', muted='#556172',
        expectedNormal='#00877f', expectedNormalSoft='rgba(0,135,127,0.11)',
        expectedNormalBorder='rgba(0,135,127,0.30)',
        expectedBand2sigma='rgba(255,192,203,0.44)', expectedBand1sigma='rgba(255,250,205,0.68)',
        previewSoft='rgba(169,104,0,0.11)', previewBorder='rgba(169,104,0,0.38)',
        ok='#1d8a5b', okSoft='rgba(29,138,91,0.12)', okBorder='rgba(29,138,91,0.28)',
        kdeStroke='#4a5a70', kdeFill='rgba(74,90,112,0.18)',
        histFill='rgba(74,90,112,0.20)', histBorder='rgba(74,90,112,0.46)',
        chipBg='#f4f7fb', surfaceSubtle='#f8fafd',
    ),
    'dark': PlotPalette(
        band2sigma='rgba(166,65,100,0.30)', band1sigma='rgba(177,153,42,0.34)',
        bandSE='rgba(48,157,83,0.42)', mean='#7AA7FF', meanFrozen='#FF7B72',
        included='#E7ECF4', pointHalo='#121926', excluded='#FF7B72', selection='#FF7B72',
        blockSeparator='#7A879B', blockOff='rgba(153,79,87,0.25)',
        blockSelecting='rgba(153,79,87,0.25)', hoverGuide='rgba(163,174,192,0.28)',
        frame='#A3AEC0', preview='#e3b341',
        background='#121926', axisLine='#263043', axisText='#a3aec0',
        invalid='#7a879b', text='#e7ecf4', muted='#a3aec0',
        expectedNormal='#54d9c5', expectedNormalSoft='rgba(84,217,197,0.14)',
        expectedNormalBorder='rgba(84,217,197,0.34)',
        expectedBand2sigma='rgba(166,65,100,0.22)', expectedBand1sigma='rgba(177,153,42,0.26)',
        previewSoft='rgba(227,179,65,0.14)', previewBorder='rgba(227,179,65,0.42)',
        ok='#56d364', okSoft='rgba(86,211,100,0.14)', okBorder='rgba(86,211,100,0.30)',
        kdeStroke='#94a6be', kdeFill='rgba(148,166,190,0.22)',
        histFill='rgba(148,166,190,0.22)', histBorder='rgba(148,166,190,0.44)',
        chipBg='#1c2536', surfaceSubtle='#161f2e',
    ),
}


def plot_palette(theme: ThemeSpec | None = None) -> PlotPalette:
    """Return the plot.* tokens for the currently resolved application theme."""
    return PALETTES[(theme or active_theme()).name]
