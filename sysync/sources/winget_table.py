from __future__ import annotations

import re


_HEADER_TOKEN_RE = re.compile(r'\S+')


def parse_winget_table(output: str) -> list[dict[str, str]]:
    """Parse the fixed-width table `winget list`/`winget upgrade` print to stdout.

    winget has no stable JSON output for these commands, so this leans on the same trick
    community winget tooling uses: header column names start at fixed character offsets,
    and every data row is padded/truncated to line up under them -- slice each row at the
    header's start offsets instead of splitting on whitespace (package names routinely
    contain spaces, which rules out a naive split).

    Lives in its own module (rather than sysync.sources.winget) so sources/base.py's
    UnmanagedSource can reuse it for Windows drift detection without a circular import --
    both winget.py and base.py depend on this, and winget.py depends on base.py."""
    lines = output.splitlines()
    header_index = next(
        (i for i, line in enumerate(lines) if line.strip().startswith('Name') and 'Id' in line),
        None,
    )
    if header_index is None or header_index + 1 >= len(lines):
        return []
    separator = lines[header_index + 1].strip()
    if not separator or set(separator) - {'-'}:
        return []

    header_line = lines[header_index]
    columns = [(match.group(), match.start()) for match in _HEADER_TOKEN_RE.finditer(header_line)]
    starts = [start for _, start in columns] + [None]

    rows: list[dict[str, str]] = []
    for line in lines[header_index + 2 :]:
        if not line.strip():
            continue
        row = {name: line[start:end].strip() for (name, start), end in zip(columns, starts[1:])}
        rows.append(row)
    return rows
