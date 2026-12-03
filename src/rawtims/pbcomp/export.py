"""Full-precision publication tables and portable JSON, replaced atomically."""
import json
import os
import tempfile
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .session import (
    FOOTNOTES,
    RUN_HEADERS,
    TABLE1_HEADERS,
    composition_text,
    result_row,
    run_row,
)


def export_composition(session, path):
    path = Path(path)
    rows = [(p, r, e) for p, r, e in session.results() if p.confirmed]
    if not rows:
        raise ValueError('Confirm at least one pair before exporting')
    for pair, result, error in rows:
        if error:
            raise ValueError(f'{pair.sample}: {error}')
    payload = {'format': 'pbcomp/1', 'session': session.to_dict(),
               'results': [{'sample': p.sample, **r.to_dict()} for p, r, _ in rows]}
    suffix = path.suffix.lower()
    if suffix not in ('.xlsx', '.json'):
        raise ValueError('Choose .xlsx or .json')
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=suffix)
    os.close(fd)
    try:
        if suffix == '.json':
            Path(temporary).write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        else:
            book = Workbook()
            book.remove(book.active)
            for name, headers, values in (
                ('Table 1', TABLE1_HEADERS, [result_row(p.sample, r) for p, r, _ in rows]),
                ('Table S1 IC', RUN_HEADERS, [run_row(r.ic_metadata['file_name'], r.ic) for _, r, _ in rows]),
                ('Table S2 DS', RUN_HEADERS, [run_row(r.ds_metadata['file_name'], r.ds) for _, r, _ in rows]),
            ):
                sheet = book.create_sheet(name)
                sheet.append(headers)
                for value_row in values:
                    sheet.append(value_row)
                    for column, cell in enumerate(sheet[sheet.max_row]):
                        if isinstance(cell.value, float):
                            if name == 'Table 1' and 1 <= column <= 10:
                                index = column if column % 2 else column - 1
                                text, _ = composition_text(value_row[index], value_row[index + 1])
                                decimals = len(text.split('.')[-1]) if '.' in text else 0
                                cell.number_format = '0' + ('.' + '0' * decimals if decimals else '')
                            elif name != 'Table 1' and column >= 6 and column % 2 == 0:
                                text, _ = composition_text(cell.value, cell.value)
                                decimals = len(text.split('.')[-1]) if '.' in text else 0
                                cell.number_format = '0' + ('.' + '0' * decimals if decimals else '')
                            else:
                                cell.number_format = '0.00000000'
                sheet.freeze_panes = 'B2'
                sheet.auto_filter.ref = sheet.dimensions
                for cell in sheet[1]:
                    cell.font = Font(bold=True, color='FFFFFF')
                    cell.fill = PatternFill('solid', fgColor='34576C')
                    cell.alignment = Alignment(wrap_text=True)
                sheet.row_dimensions[1].height = 32
                for column in sheet.columns:
                    sheet.column_dimensions[column[0].column_letter].width = 24 if column[0].column == 1 else 18
                sheet.append([])
                for note in FOOTNOTES:
                    sheet.append([note])
                sheet.append([f"Uncertainty scheme: {session.settings['scheme']}; spike: {session.spike.id} / {session.spike.version}."])
            book.save(temporary)
            book.close()
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path
