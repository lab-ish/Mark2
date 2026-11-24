"""Turns a scanned PDF of the printed test sheets (print/*.pdf of gen.py) into test data for tools/e2e/run.py.

Each page is rendered at the resolution of its scanned image into images/<set>/<sheet>.png, and
expected.csv and marks.csv are written from print/expected.csv of the generated test data.

Run in the tools container (docker/compose.yaml):
  python3 tools/testdata/scans.py --scan /in/scans/<scan>.pdf --print /data/<testdata>/print --out /data/<scan data>
      [--sheets print-01-normal print-02-normal ...]   # sheet of each page (default: print/expected.csv order)
"""

import argparse
import csv
from pathlib import Path

import pymupdf


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--scan", type=Path, required=True, help="scanned PDF, one sheet per page")
    p.add_argument("--print", dest="print_dir", type=Path, required=True, help="print/ directory of gen.py")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--set", default="scanned", help="set name in the report")
    p.add_argument("--sheets", nargs="*", help="sheet name of each page")
    args = p.parse_args()

    with (args.print_dir / "expected.csv").open(encoding="utf-8") as f:
        rows = list(csv.reader(f))
    header, expected = rows[0], {r[0]: r[1:] for r in rows[1:]}

    doc = pymupdf.open(args.scan)
    sheets = args.sheets or list(expected)
    if len(sheets) != len(doc):
        raise SystemExit(f"{len(doc)} pages but {len(sheets)} sheets")

    out_rows, mark_rows = [], []
    images = args.out / "images" / args.set
    images.mkdir(parents=True, exist_ok=True)
    for page, sheet in zip(doc, sheets):
        # Render at the resolution of the scanned image (e.g. 400 dpi)
        info = page.get_image_info()
        dpi = round(info[0]["width"] / info[0]["bbox"][2] * 72) if info else 300
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
        name = f"{sheet}.png"
        pix.save(images / name)
        print(f"  page {page.number + 1} -> {args.set}/{name} ({pix.width}x{pix.height}, {dpi} dpi)")

        answers = expected[sheet]
        out_rows.append([args.set, name] + answers)
        for qi, a in enumerate(answers):
            mark_rows += [[name, qi + 1, v, "printed-sheet"] for v in filter(None, a.split(";"))]

    with (args.out / "expected.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["set", "file"] + header[1:])
        w.writerows(out_rows)
    with (args.out / "marks.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["file", "question", "value", "style"])
        w.writerows(mark_rows)


if __name__ == "__main__":
    main()
