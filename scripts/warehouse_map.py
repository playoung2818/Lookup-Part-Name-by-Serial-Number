"""Generate a PDF warehouse map from item_info."Location" (read-only).

Codes look like A4R3: shelf unit A4, level R3. Extra text after the code (e.g. "Cbl-W.2 Bin")
is kept as a note. "DNF" / "not found" entries are listed separately.

Usage:  python scripts/warehouse_map.py [output.pdf]
The drawing is a schematic grouped by shelf letter; it is not to scale.
"""
import html
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import create_engine, text  # noqa: E402

from config import Config  # noqa: E402

EDGE = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
CODE = re.compile(r'\b([A-Z])(\d+)(?:R(\d+))?\b')
MISSING = re.compile(r'\bDNF\b|not\s*f(ou)?nd|did not find|could not find', re.I)


def load_items():
    engine = create_engine(Config.SQLALCHEMY_DATABASE_URI)
    with engine.connect() as connection:
        return connection.execute(text(
            'select "Name", "Part Name", "Description", "On Hand - WIP", "Location" '
            'from item_info where nullif(trim("Location"), \'\') is not null')).mappings().all()


def classify(items):
    placed = defaultdict(list)          # (letter, unit, level|None) -> items
    missing, unknown = [], []
    for item in items:
        raw = item['Location'].strip()
        match = CODE.search(raw.upper())
        flagged = bool(MISSING.search(raw))
        if not match:
            (missing if flagged else unknown).append(item)
            continue
        letter, unit, level = match.group(1), int(match.group(2)), match.group(3)
        note = (raw[:match.start()] + raw[match.end():]).strip(' -()')
        entry = dict(item, note=note, flagged=flagged)
        placed[(letter, unit, int(level) if level else None)].append(entry)
        if flagged:
            missing.append(item)
    return placed, missing, unknown


def esc(value):
    return html.escape('' if value is None else str(value))


def shade(count, peak):
    if not count:
        return '#ffffff'
    strength = 0.15 + 0.75 * count / peak
    return f'rgba(37, 99, 235, {strength:.2f})'


def build_html(placed, missing, unknown, total):
    letters = sorted({key[0] for key in placed})
    peak = max(len(v) for v in placed.values())
    levels = max([key[2] or 0 for key in placed] + [1])
    out = [f'''<!doctype html><html><head><meta charset="utf-8"><style>
@page {{ size: letter landscape; margin: 12mm; }}
body {{ font: 10px "Segoe UI", Arial, sans-serif; color: #1f2937; }}
h1 {{ font-size: 20px; margin: 0; }} h2 {{ font-size: 14px; margin: 14px 0 6px; }}
.meta {{ color: #6b7280; margin: 2px 0 10px; }}
.aisle {{ border: 1.5px solid #374151; border-radius: 6px; padding: 8px 10px; margin-bottom: 10px; break-inside: avoid; }}
.aisle-title {{ font-weight: 700; font-size: 13px; margin-bottom: 6px; }}
.units {{ display: flex; gap: 6px; flex-wrap: wrap; }}
.unit {{ width: 78px; border: 1px solid #6b7280; border-radius: 4px; overflow: hidden; }}
.unit-name {{ background: #e5e7eb; text-align: center; font-weight: 700; font-size: 12px; padding: 2px; }}
.cell {{ border-top: 1px solid #d1d5db; height: 22px; display: flex; justify-content: space-between; align-items: center; padding: 0 5px; }}
.cell b {{ font-size: 11px; }} .lvl {{ color: #374151; }} .empty {{ color: #9ca3af; }}
.legend {{ display: flex; gap: 14px; align-items: center; color: #4b5563; margin: 4px 0 8px; }}
.sw {{ display: inline-block; width: 14px; height: 10px; border: 1px solid #9ca3af; vertical-align: middle; margin-right: 3px; }}
table {{ width: 100%; border-collapse: collapse; }} th, td {{ border-bottom: 1px solid #e5e7eb; padding: 2px 4px; text-align: left; vertical-align: top; }}
th {{ background: #f3f4f6; }} tr.loc td {{ background: #e5e7eb; font-weight: 700; font-size: 11px; border-top: 1.5px solid #374151; }}
.flag {{ color: #b91c1c; font-weight: 700; }} .num {{ text-align: right; }}
.page {{ break-before: page; }}
</style></head><body>
<h1>NTA Warehouse Map</h1>
<div class="meta">Generated {datetime.now():%Y-%m-%d %H:%M} from item_info &middot; {total} items with a location &middot;
schematic, not to scale (unit = shelf, R = level as written in the code)</div>
<div class="legend"><span><span class="sw" style="background:{shade(1, peak)}"></span>few items</span>
<span><span class="sw" style="background:{shade(peak, peak)}"></span>{peak} items (most)</span>
<span><span class="sw"></span>no items recorded</span></div>''']
    for letter in letters:
        units = sorted({key[1] for key in placed if key[0] == letter})
        count = sum(len(v) for k, v in placed.items() if k[0] == letter)
        out.append(f'<div class="aisle"><div class="aisle-title">Shelf row {letter} &middot; {count} items</div><div class="units">')
        for unit in range(1, max(units) + 1):
            out.append(f'<div class="unit"><div class="unit-name">{letter}{unit}</div>')
            unit_levels = [key[2] for key in placed if key[:2] == (letter, unit)]
            if unit_levels and all(level is None for level in unit_levels):
                n = len(placed[(letter, unit, None)])
                out.append(f'<div class="cell" style="background:{shade(n, peak)};height:{22 * levels}px">'
                           f'<span class="lvl">no level</span><b>{n}</b></div>')
            else:
                for level in range(1, levels + 1):
                    n = len(placed.get((letter, unit, level), []))
                    label = f'<b>{n}</b>' if n else '<span class="empty">&ndash;</span>'
                    out.append(f'<div class="cell" style="background:{shade(n, peak)}"><span class="lvl">R{level}</span>{label}</div>')
                if (letter, unit, None) in placed:
                    out.append(f'<div class="cell"><span class="lvl">no level</span><b>{len(placed[(letter, unit, None)])}</b></div>')
            out.append('</div>')
        out.append('</div></div>')
    if missing or unknown:
        out.append(f'<div class="meta"><span class="flag">{len(missing)} items marked not found (DNF)</span>'
                   f'{f" &middot; {len(unknown)} with an unreadable location" if unknown else ""} &middot; listed at the end.</div>')

    out.append('<h2 class="page">Location index</h2><table><tr><th>Item</th><th>Part name</th>'
               '<th>Description</th><th class="num">On hand</th><th>Note</th></tr>')
    for key in sorted(placed, key=lambda k: (k[0], k[1], k[2] or 0)):
        letter, unit, level = key
        rows = sorted(placed[key], key=lambda i: str(i['Name']))
        out.append(f'<tr class="loc"><td colspan="5">{letter}{unit}{f"R{level}" if level else ""} &middot; {len(rows)} items</td></tr>')
        for item in rows:
            note = esc(item['note']) + (' <span class="flag">DNF</span>' if item['flagged'] else '')
            out.append(f'<tr><td>{esc(item["Name"])}</td><td>{esc(item["Part Name"])}</td>'
                       f'<td>{esc((item["Description"] or "")[:90])}</td><td class="num">{esc(item["On Hand - WIP"])}</td><td>{note}</td></tr>')
    out.append('</table>')
    if missing or unknown:
        out.append('<h2>Needs attention</h2><table><tr><th>Item</th><th>Part name</th><th>Location as written</th></tr>')
        for item in sorted(missing + unknown, key=lambda i: str(i['Name'])):
            out.append(f'<tr><td>{esc(item["Name"])}</td><td>{esc(item["Part Name"])}</td>'
                       f'<td class="flag">{esc(item["Location"])}</td></tr>')
        out.append('</table>')
    out.append('</body></html>')
    return '\n'.join(out)


def main():
    target = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / 'Warehouse Map.pdf').resolve()
    items = load_items()
    placed, missing, unknown = classify(items)
    with tempfile.TemporaryDirectory() as folder:
        page = Path(folder) / 'map.html'
        page.write_text(build_html(placed, missing, unknown, len(items)), encoding='utf-8')
        subprocess.run([EDGE, '--headless=new', '--disable-gpu', '--no-first-run', f'--user-data-dir={folder}\\edge',
                        '--no-pdf-header-footer', f'--print-to-pdf={target}', page.as_uri()],
                       check=True, timeout=120, capture_output=True)
    print(f'{target}  ({len(items)} items, {len(placed)} locations, {len(missing)} not found, {len(unknown)} unreadable)')


if __name__ == '__main__':
    main()
