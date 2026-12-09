"""Small offline help resources, shared by checkout and frozen builds."""
from pathlib import Path
import sys


HELP_FILES = ('shared-selection', 'selection-blocked')
FALLBACKS = {
    'shared-selection': (
        "# Why can't I pick cycles separately?\n\n"
        "Strict Pb ratios share one cycle selection. Rejecting a cycle in one "
        "strict ratio rejects it throughout the group. Loose ratios remain independent.\n\n"
        "[Read the user guide](guide:shared-cycle-selection)."
    ),
    'selection-blocked': (
        "This edit would break the shared cycle selection. "
        "Keep strict ratios together, or use Unify selection for a frozen legacy reduction."
    ),
}


def help_path(name: str) -> Path:
    if name not in HELP_FILES:
        raise ValueError(f'Unknown help resource: {name}')
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS) / 'guide/help' / f'{name}.md'
    return Path(__file__).resolve().parents[2] / 'docs/help' / f'{name}.md'


def help_markdown(name: str) -> str:
    path = help_path(name)
    try:
        return path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return FALLBACKS[name]


def check_help_resources() -> None:
    """Smoke checks must fail instead of silently accepting checkout fallbacks."""
    for name in HELP_FILES:
        path = help_path(name)
        if not path.is_file() or not path.read_text(encoding='utf-8').strip():
            raise RuntimeError(f'Missing or empty bundled help file: {path}')
