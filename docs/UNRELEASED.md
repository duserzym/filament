Tripoli clipboard output for imported legacy projects now reproduces legacy
cycle-order statistics, including last-digit cancellation and Framework E7
rounding. Function detail shows a compact Tripoli-exact comparison; stable
statistics and published measured-ratio rows are unchanged.

Parity audits add `--strict` and per-project eight-digit text counts, discover
arbitrary sample/fraction spreadsheet labels, skip empty workbooks, and identify
nonselected projects only with a complete exact pasted-value match, including
same-workbook siblings with different saved masks. Strict exactness applies only
to pasted clipboard values; other audit checks retain documented roundoff bounds.
Reports expose failed rows and missing fraction/element sheet coverage, and strict
exit success requires a complete workbook-backed match for every referenced group.
