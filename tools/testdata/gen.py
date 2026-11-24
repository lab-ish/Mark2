"""Generates marked answer sheet images with known answers for testing Mark2.

The answer sheet PDF and its layout spreadsheet (the same file Mark2 loads) are the inputs.
Layout coordinates are in PDF points (A4: 595 x 842), so marks are drawn exactly on the areas.

Output (in --out):
  images/<set>/<name>.png|jpg   images to load into Mark2, one directory per set
  expected.csv                  the answers Mark2 should read (set, file, q1..qN)
  marks.csv                     every drawn mark with its style (for the per-style report)
  print/<name>.pdf              marked answer sheets to print and scan, with print/expected.csv

Run in the tools container (docker/compose.yaml):
  python3 tools/testdata/gen.py --pdf /in/ans_sheet/<sheet>.pdf --layout /in/ans_sheet/<layout>.xlsx --out /data/<dir>
"""

import argparse
import csv
import io
import math
import random
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import openpyxl
import pymupdf
from PIL import Image, ImageDraw, ImageFilter


@dataclass
class Area:
    x: float
    y: float
    w: float
    h: float
    value: int


@dataclass
class Question:
    text: str
    page: int
    type: int
    areas: list[Area] = field(default_factory=list)


def load_layout(path: Path) -> list[Question]:
    """Reads the layout spreadsheet the same way as Mark2 (Survey.SetupPositionsFromFile)."""
    sheet = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    rows = [list(r) for r in sheet.iter_rows(values_only=True)]

    def cell(row, i):
        return row[i] if i < len(row) else None

    header = rows[0]
    values = [int(cell(header, i * 4)) for i in range(1, len(header) // 4 + 1) if cell(header, i * 4) is not None]

    questions = []
    for row in rows[3:]:
        if cell(row, 2) is None or cell(row, 3) is None:
            continue
        q = Question(str(cell(row, 1)), int(cell(row, 2)), int(cell(row, 3)))
        for j in range(1, len(row) // 4 + 1):
            box = [cell(row, j * 4 + k) for k in range(4)]
            if None in box:
                continue
            q.areas.append(Area(*map(float, box), values[j - 1]))
        questions.append(q)
    return questions


# Mark styles. "expected" says whether a person reads the mark as marked.
# ink: gray level of the pencil (0 = black, 255 = white)
STYLES = {
    "normal":   dict(ink=(30, 70), scale=1.0, half=False, shift=0.0, expected=True),
    "light1":   dict(ink=(120, 140), scale=1.0, half=False, shift=0.0, expected=True),
    "light2":   dict(ink=(160, 180), scale=1.0, half=False, shift=0.0, expected=True),
    "light3":   dict(ink=(195, 210), scale=1.0, half=False, shift=0.0, expected=True),
    "half":     dict(ink=(30, 70), scale=1.0, half=True, shift=0.0, expected=True),
    "small":    dict(ink=(30, 70), scale=0.6, half=False, shift=0.0, expected=True),
    "overflow": dict(ink=(30, 70), scale=1.3, half=False, shift=0.35, expected=True),
    "erased":   dict(ink=(215, 230), scale=1.0, half=False, shift=0.0, expected=False),
    # Filled ovals printed on the sheet itself (e.g. the check pattern): not drawn, always expected
    "printed":  dict(expected=True),
}


@dataclass
class Mark:
    question: int  # 0-based
    value: int
    style: str


def find_printed(pdf_page, questions, dpi=200, threshold=0.5) -> dict[int, list[int]]:
    """Finds the areas already filled on the blank sheet: question index -> values.
    The sample sheet has a fixed check pattern of filled ovals (no outline to mark) at the bottom right."""
    pix = pdf_page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    s = dpi / 72.0
    printed = {}
    for qi, q in enumerate(questions):
        for area in q.areas:
            box = a[int(area.y * s):int((area.y + area.h) * s), int(area.x * s):int((area.x + area.w) * s)]
            if (box < 128).mean() > threshold:
                printed.setdefault(qi, []).append(area.value)
    return printed


def choose_answers(questions, rng, style="normal", blank=0.06, multiple=0.06, erased=False, printed=None):
    """Chooses the marks of one sheet: mostly one mark per question, some blank, some multiple.
    Questions with printed marks are not marked by hand; their printed marks are part of the answers."""
    marks = []
    for qi, q in enumerate(questions):
        if printed and qi in printed:
            marks += [Mark(qi, v, "printed") for v in printed[qi]]
            continue
        if q.type != 1 or not q.areas:
            continue
        r = rng.random()
        n = 0 if r < blank else 2 if r < blank + multiple else 1
        chosen = rng.sample(q.areas, min(n, len(q.areas)))
        marks += [Mark(qi, a.value, style) for a in chosen]
        if erased:
            rest = [a for a in q.areas if a not in chosen]
            if rest:
                marks.append(Mark(qi, rng.choice(rest).value, "erased"))
    return marks


def expected_answers(questions, marks):
    answers = [[] for _ in questions]
    for m in marks:
        if STYLES[m.style]["expected"]:
            answers[m.question].append(m.value)
    # Mark2 lists the values in the order of the areas
    order = [{a.value: i for i, a in enumerate(q.areas)} for q in questions]
    return [";".join(str(v) for v in sorted(a, key=lambda v: order[qi][v])) for qi, a in enumerate(answers)]


def mark_ellipse(area: Area, style: dict, rng) -> tuple[float, float, float, float]:
    """The bounding box (pt) of the pencil mark for an area, with a little hand jitter."""
    cx = area.x + area.w / 2 + area.w * style["shift"] + rng.uniform(-0.4, 0.4)
    cy = area.y + area.h / 2 + rng.uniform(-0.6, 0.6)
    w = (area.w + 1.0) * style["scale"] * rng.uniform(0.95, 1.05)
    h = (area.h + 1.0) * style["scale"] * rng.uniform(0.95, 1.05)
    return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2


def render_sheet(pdf_page, questions, marks, dpi, rng) -> Image.Image:
    """Renders the answer sheet in grayscale and draws the marks like pencil."""
    pix = pdf_page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    sheet = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    s = dpi / 72.0

    ink = Image.new("L", sheet.size, 255)
    draw = ImageDraw.Draw(ink)
    for m in marks:
        if m.style == "printed":
            continue
        st = STYLES[m.style]
        area = next(a for a in questions[m.question].areas if a.value == m.value)
        x0, y0, x1, y1 = mark_ellipse(area, st, rng)
        level = rng.randint(*st["ink"])
        if st["half"]:
            # Only the lower half is filled, as a hurried mark
            mask = Image.new("L", sheet.size, 0)
            ImageDraw.Draw(mask).ellipse([x0 * s, y0 * s, x1 * s, y1 * s], fill=255)
            ImageDraw.Draw(mask).rectangle([0, 0, sheet.width, (y0 + y1) / 2 * s], fill=0)
            ink.paste(level, mask=mask)
        else:
            draw.ellipse([x0 * s, y0 * s, x1 * s, y1 * s], fill=level)

    # Pencil texture: graphite does not cover the paper evenly
    a = np.asarray(ink, dtype=np.float32)
    grain = np.random.default_rng(rng.randrange(1 << 30)).normal(0, 18, a.shape)
    a = np.where(a < 255, np.clip(a + grain, 0, 254), 255)
    ink = Image.fromarray(a.astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.6))

    # Pencil on paper darkens it (multiply)
    out = np.asarray(sheet, dtype=np.float32) * np.asarray(ink, dtype=np.float32) / 255.0
    return Image.fromarray(out.astype(np.uint8))


def degrade(img: Image.Image, rng, angle=1.0, shift=12, noise=6.0) -> Image.Image:
    """Makes the image look scanned: rotation, scaling, shift, blur and noise."""
    w, h = img.size
    scale = rng.uniform(0.98, 1.02)
    img = img.resize((round(w * scale), round(h * scale)), Image.BICUBIC)
    img = img.rotate(rng.uniform(-angle, angle), resample=Image.BICUBIC, expand=False, fillcolor=255)
    canvas = Image.new("L", (w, h), 255)
    canvas.paste(img, ((w - img.width) // 2 + rng.randint(-shift, shift),
                       (h - img.height) // 2 + rng.randint(-shift, shift)))
    canvas = canvas.filter(ImageFilter.GaussianBlur(0.5))
    a = np.asarray(canvas, dtype=np.float32)
    a += np.random.default_rng(rng.randrange(1 << 30)).normal(0, noise, a.shape)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def save(img: Image.Image, path: Path, jpeg_quality=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if jpeg_quality:
        img.save(path, "JPEG", quality=jpeg_quality)
    else:
        img.save(path, "PNG", optimize=True)


# Image sets: (set name, number of images, options)
SETS = [
    # Clean renders: Mark2 should read all of them correctly
    ("clean", 4, dict(style="normal", dpi=200)),
    # Scanner-like images with normal marks: should also be read correctly
    ("scan", 6, dict(style="normal", dpi=200, degrade=True, jpeg=85)),
    ("scan300", 2, dict(style="normal", dpi=300, degrade=True, jpeg=90)),
    # Hard cases, one style per image
    ("light1", 2, dict(style="light1", dpi=200, degrade=True)),
    ("light2", 2, dict(style="light2", dpi=200, degrade=True)),
    ("light3", 2, dict(style="light3", dpi=200, degrade=True)),
    ("half", 2, dict(style="half", dpi=200, degrade=True)),
    ("small", 2, dict(style="small", dpi=200, degrade=True)),
    ("overflow", 2, dict(style="overflow", dpi=200, degrade=True)),
    ("erased", 2, dict(style="normal", erased=True, dpi=200, degrade=True)),
]


def write_csv(path: Path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def generate_images(pdf, questions, out: Path, rng, sets):
    page = pdf[0]
    printed = find_printed(page, questions)
    print(f"printed marks: { {qi + 1: v for qi, v in printed.items()} }")
    expected, mark_rows = [], []
    for set_name, count, opt in sets:
        for n in range(1, count + 1):
            name = f"{set_name}-{n:03d}"
            marks = choose_answers(questions, rng, opt["style"], erased=opt.get("erased", False), printed=printed)
            img = render_sheet(page, questions, marks, opt["dpi"], rng)
            if opt.get("degrade"):
                img = degrade(img, rng)
            ext = ".jpg" if opt.get("jpeg") else ".png"
            save(img, out / "images" / set_name / (name + ext), opt.get("jpeg"))
            expected.append([set_name, name + ext] + expected_answers(questions, marks))
            mark_rows += [[name + ext, m.question + 1, m.value, m.style] for m in marks]
            print(f"  {set_name}/{name}{ext}")
    header = ["set", "file"] + [f"q{i + 1}" for i in range(len(questions))]
    write_csv(out / "expected.csv", header, expected)
    write_csv(out / "marks.csv", ["file", "question", "value", "style"], mark_rows)


# Sheets to print: marks drawn as vector ovals, with gray levels from black to faint
PRINT_SHEETS = [
    ("print-01-normal", dict(gray=lambda qi: 0.15)),
    ("print-02-normal", dict(gray=lambda qi: 0.15)),
    # Gray level changes question by question: 0.15 (dark) to 0.80 (faint)
    ("print-03-gradient", dict(gray=lambda qi: (0.15, 0.40, 0.55, 0.65, 0.75, 0.80)[qi % 6])),
    ("print-04-light", dict(gray=lambda qi: 0.60)),
]


def generate_print(pdf_path: Path, questions, out: Path, rng):
    expected = []
    printed = find_printed(pymupdf.open(pdf_path)[0], questions)
    for name, opt in PRINT_SHEETS:
        doc = pymupdf.open(pdf_path)
        page = doc[0]
        marks = choose_answers(questions, rng, "normal", printed=printed)
        for m in marks:
            if m.style == "printed":
                continue
            area = next(a for a in questions[m.question].areas if a.value == m.value)
            x0, y0, x1, y1 = mark_ellipse(area, STYLES["normal"], rng)
            g = opt["gray"](m.question)
            page.draw_oval(pymupdf.Rect(x0, y0, x1, y1), color=None, fill=(g, g, g), overlay=True)
        (out / "print").mkdir(parents=True, exist_ok=True)
        doc.save(out / "print" / f"{name}.pdf")
        expected.append([name] + expected_answers(questions, marks))
        print(f"  print/{name}.pdf")
    header = ["sheet"] + [f"q{i + 1}" for i in range(len(questions))]
    write_csv(out / "print" / "expected.csv", header, expected)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pdf", type=Path, required=True, help="answer sheet PDF")
    p.add_argument("--layout", type=Path, required=True, help="layout spreadsheet (xlsx)")
    p.add_argument("--out", type=Path, required=True, help="output directory")
    p.add_argument("--seed", type=int, default=20261124)
    p.add_argument("--bulk", type=int, default=0,
                   help="instead of the test sets, generate this many scanner-like images (set 'bulk')")
    p.add_argument("--dpi", type=int, default=200, help="resolution of the --bulk images")
    args = p.parse_args()

    questions = load_layout(args.layout)
    print(f"{len(questions)} questions, types {sorted({q.type for q in questions})}")
    rng = random.Random(args.seed)
    pdf = pymupdf.open(args.pdf)

    if args.bulk:
        generate_images(pdf, questions, args.out, rng,
                        [("bulk", args.bulk, dict(style="normal", dpi=args.dpi, degrade=True, jpeg=85))])
        return

    generate_images(pdf, questions, args.out, rng, SETS)
    generate_print(args.pdf, questions, args.out, rng)


if __name__ == "__main__":
    main()
