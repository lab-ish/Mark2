"""End-to-end test of Mark2: loads the layout and images in headless Chromium, runs the recognition,
downloads the result spreadsheet, and compares it with the expected answers of tools/testdata/gen.py.

Run in the tools container (docker/compose.yaml), with the web server up (docker/mark2.sh up):
  python3 tools/e2e/run.py --layout /in/ans_sheet/<layout>.xlsx --data /data/<testdata> --out /data/<report dir>
"""

import argparse
import csv
import datetime
import io
import os
import re
import time
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl
from playwright.sync_api import sync_playwright


# The mark styles of tools/testdata/gen.py
STYLE_NOTES = {
    "normal": "dark pencil, filled",
    "light1": "light pencil (gray 120-140)",
    "light2": "lighter pencil (gray 160-180)",
    "light3": "faint pencil (gray 195-210)",
    "half": "only the lower half filled",
    "small": "60% of the oval",
    "overflow": "130%, shifted to the right",
    "erased": "erased trace (gray 215-230), not a mark",
    "printed": "printed on the sheet (check pattern)",
}


def run_mark2(url, layout: Path, images: list[Path], out: Path, area: int, color: int, timeout_s: int, after=None):
    """Runs one recognition in the browser and returns the path of the downloaded spreadsheet.
    after(page, xlsx) runs more checks on the result page and returns lines for the report."""
    console = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 2000}, accept_downloads=True,
                                # The test server uses a self-signed certificate (docker/mark2.sh cert)
                                ignore_https_errors=True)
        page.on("console", lambda m: console.append(f"[{m.type}] {m.text}"))
        page.on("pageerror", lambda e: console.append(f"[pageerror] {e}"))

        page.goto(url)
        page.get_by_text("Load Layout").wait_for(timeout=120_000)
        page.set_input_files("#layoutFileInput", str(layout))
        page.get_by_text("Layout file loaded.").wait_for()
        page.set_input_files("#imageFilesInput", [str(i) for i in images])
        page.get_by_text(f"{len(images)} images loaded.").wait_for()

        if (area, color) != (40, 10):
            set_thresholds(page, area, color)

        start = time.monotonic()
        # The FABs are rendered as <label>, so find them by their text
        page.get_by_text("Start Recognition", exact=True).click()
        download_button = page.get_by_text("Download", exact=True)
        download_button.wait_for(timeout=timeout_s * 1000)
        elapsed = time.monotonic() - start

        with page.expect_download() as d:
            download_button.click()
        xlsx = out / d.value.suggested_filename
        d.value.save_as(xlsx)
        page.screenshot(path=out / "result-page.png", full_page=True)
        extra = after(page, xlsx) if after else []
        browser.close()
    return xlsx, elapsed, console, extra


def check_log_images(page, out: Path, xlsx: Path, images: list[Path], samples: int, timeout_s: int):
    """Step 1: saves all the result (log) images as a ZIP file and checks it.
    - one PNG per image, named as the single download (Mark2-Log-<image name>.png), of the image size
    - the first images are the same bytes as the single download from the result card
    - the spreadsheet downloaded again is the same (saving the images does not change the answers)"""
    from PIL import Image

    lines = ["", "## Result images (ZIP)", ""]
    ok = True

    start = time.monotonic()
    button = page.get_by_text("Download Result Images", exact=True)
    with page.expect_download(timeout=timeout_s * 1000) as d:
        button.click()
    zip_path = out / d.value.suggested_filename
    d.value.save_as(zip_path)
    elapsed = time.monotonic() - start
    button.wait_for()  # the button comes back when the saving has finished
    lines.append(f"- File: {zip_path.name} ({zip_path.stat().st_size / 1e6:.1f} MB, {elapsed:.1f} s)")

    with zipfile.ZipFile(zip_path) as z:
        entries = {i.filename: z.read(i) for i in z.infolist()}
    expected_names = {f"Mark2-Log-{i.stem}.png" for i in images}
    ok &= check(lines, "One entry per image", len(entries) == len(images), f"{len(entries)} entries / {len(images)} images")
    ok &= check(lines, "Entry names", set(entries) == expected_names,
                f"missing {sorted(expected_names - set(entries))[:5]}, extra {sorted(set(entries) - expected_names)[:5]}")

    sizes = {i.stem: Image.open(i).size for i in images}
    bad = []
    for name, data in entries.items():
        img = Image.open(io.BytesIO(data))
        if img.format != "PNG" or img.size != sizes.get(name[len("Mark2-Log-"):-4]):
            bad.append(name)
    ok &= check(lines, "Valid PNG of the image size", not bad, f"{len(bad)} bad: {bad[:5]}")

    # The single download of the first images, going right with the arrow of the result card
    card = page.locator(".mud-card").last
    order = sorted(images, key=lambda i: natural_key(i.name))
    same = []
    for n, image in enumerate(order[:samples]):
        if n > 0:
            card.locator(".mud-fab").nth(1).click()
        card.locator(".mud-card-header").get_by_text(image.name, exact=True).wait_for()
        # The button is rendered again (enabled) when the log image has been loaded
        download = card.locator(".mud-card-header button:not([disabled])")
        download.wait_for(timeout=timeout_s * 1000)
        with page.expect_download() as d:
            download.click()
        single = Path(d.value.path()).read_bytes()
        same.append(d.value.suggested_filename == f"Mark2-Log-{image.stem}.png"
                    and entries.get(d.value.suggested_filename) == single)
    ok &= check(lines, f"Same bytes as the single download (first {len(same)})", all(same), f"{same}")

    with page.expect_download() as d:
        page.get_by_text("Download", exact=True).click()
    again = out / ("again-" + d.value.suggested_filename)
    d.value.save_as(again)
    ok &= check(lines, "Spreadsheet unchanged after saving the images", read_result(again) == read_result(xlsx), "")

    lines.insert(3, f"- Result: {'PASS' if ok else 'FAIL'}")
    return lines


def check(lines, name, passed, detail):
    lines.append(f"- [{'x' if passed else ' '}] {name}" + ("" if passed or not detail else f": {detail}"))
    return passed


def natural_key(name):
    """Close to the natural sort of Mark2 (NaturalSort.Extension, ignoring case)."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def set_thresholds(page, area, color):
    """Moves the two sliders of the advanced settings with the keyboard (one step per key)."""
    page.get_by_text("Advanced Settings").click()
    sliders = page.locator("input[type=range]")
    for index, (value, default) in enumerate(((area, 40), (color, 10))):
        slider = sliders.nth(index)
        slider.focus()
        key = "ArrowRight" if value > default else "ArrowLeft"
        for _ in range(abs(value - default)):
            slider.press(key)


def read_result(xlsx: Path) -> dict[str, list[str]]:
    """Reads Mark2's spreadsheet: file name -> answer of each question ('' for no mark, 'a;b' for multiple)."""
    sheet = openpyxl.load_workbook(xlsx).worksheets[0]
    result = {}
    for row in sheet.iter_rows(min_row=3, values_only=True):
        if row[1] is None:
            continue
        answers = ["" if v is None else str(int(v)) if isinstance(v, (int, float)) else str(v) for v in row[2:]]
        # Mark2 joins the names of the pages of one sheet with ';'; the test sheets have one page
        result[row[1]] = answers
    return result


def compare(expected_rows, marks_rows, result):
    """Counts the results per set: question accuracy, missed and extra marks, and per mark style."""
    styles = defaultdict(lambda: defaultdict(set))  # file -> question -> {(value, style)}
    for m in marks_rows:
        styles[m["file"]][int(m["question"])].add((m["value"], m["style"]))

    per_set = defaultdict(Counter)
    per_style = defaultdict(Counter)
    mismatches = []
    for row in expected_rows:
        file, set_name = row["file"], row["set"]
        questions = [k for k in row if k.startswith("q")]
        got = result.get(file)
        per_set[set_name]["images"] += 1
        if got is None:
            per_set[set_name]["missing_images"] += 1
            continue
        for i, q in enumerate(questions):
            exp = set(filter(None, row[q].split(";")))
            act = set(filter(None, (got[i] if i < len(got) else "").split(";")))
            per_set[set_name]["questions"] += 1
            per_set[set_name]["correct"] += exp == act
            per_set[set_name]["missed"] += len(exp - act)
            per_set[set_name]["extra"] += len(act - exp)
            if exp != act:
                mismatches.append((set_name, file, i + 1, row[q], got[i] if i < len(got) else ""))
            for value, style in styles[file][i + 1]:
                per_style[style]["marks"] += 1
                per_style[style]["read_as_marked"] += value in act
    return per_set, per_style, mismatches


def report(path: Path, args, images, elapsed, per_set, per_style, mismatches, console, extra=()):
    lines = [
        f"# Mark2 E2E report ({datetime.datetime.now():%Y-%m-%d %H:%M})",
        "",
        f"- URL: {args.url}",
        f"- Test data: {args.data}",
        f"- Images: {len(images)}",
        f"- Area threshold: {args.area}, color threshold: {args.color}",
        f"- Recognition time: {elapsed:.1f} s",
        "",
        "## Per set",
        "",
        "| Set | Images | Questions correct | Accuracy | Missed marks | Extra marks |",
        "|--|--:|--:|--:|--:|--:|",
    ]
    for s, c in per_set.items():
        acc = c["correct"] / c["questions"] * 100 if c["questions"] else 0
        lines.append(f"| {s} | {c['images'] - c['missing_images']}/{c['images']} | {c['correct']}/{c['questions']} "
                     f"| {acc:.1f}% | {c['missed']} | {c['extra']} |")
    lines += [
        "",
        "## Per mark style",
        "",
        "Rate of drawn marks that Mark2 read as marked. For `erased`, the expected rate is 0%.",
        "",
        "| Style | Description | Marks | Read as marked |",
        "|--|--|--:|--:|",
    ]
    for s, c in sorted(per_style.items()):
        lines.append(f"| {s} | {STYLE_NOTES.get(s, '')} | {c['marks']} | {c['read_as_marked'] / c['marks'] * 100:.1f}% |")
    lines += ["", f"## Mismatches ({len(mismatches)})", ""]
    if mismatches:
        lines += ["| Set | File | Question | Expected | Mark2 |", "|--|--|--:|--|--|"]
        lines += [f"| {s} | {f} | {q} | {e} | {a} |" for s, f, q, e, a in mismatches[:200]]
        if len(mismatches) > 200:
            lines.append(f"\n... and {len(mismatches) - 200} more")
    lines += list(extra)
    errors = [c for c in console if c.startswith(("[error]", "[pageerror]"))]
    lines += ["", f"## Browser errors ({len(errors)})", ""] + [f"- `{e}`" for e in errors[:50]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=os.environ.get("MARK2_URL", "http://web/"))
    p.add_argument("--layout", type=Path, required=True)
    p.add_argument("--data", type=Path, required=True, help="output directory of tools/testdata/gen.py")
    p.add_argument("--sets", nargs="*", help="sets to test (default: all)")
    p.add_argument("--out", type=Path, required=True, help="directory for the report and the spreadsheet")
    p.add_argument("--area", type=int, default=40, help="area threshold (%%)")
    p.add_argument("--color", type=int, default=10, help="color threshold (%%)")
    p.add_argument("--timeout", type=int, default=600, help="seconds to wait for the recognition")
    p.add_argument("--logs", action="store_true",
                   help="also save all the result images as a ZIP file and check it (Step 1)")
    p.add_argument("--log-samples", type=int, default=3,
                   help="number of images to compare with the single download")
    args = p.parse_args()

    with (args.data / "expected.csv").open(encoding="utf-8") as f:
        expected_rows = [r for r in csv.DictReader(f) if not args.sets or r["set"] in args.sets]
    with (args.data / "marks.csv").open(encoding="utf-8") as f:
        files = {r["file"] for r in expected_rows}
        marks_rows = [r for r in csv.DictReader(f) if r["file"] in files]
    images = [args.data / "images" / r["set"] / r["file"] for r in expected_rows]

    args.out.mkdir(parents=True, exist_ok=True)
    after = (lambda page, xlsx: check_log_images(page, args.out, xlsx, images, args.log_samples, args.timeout)) \
        if args.logs else None
    xlsx, elapsed, console, extra = run_mark2(args.url, args.layout, images, args.out, args.area, args.color,
                                              args.timeout, after)
    result = read_result(xlsx)
    per_set, per_style, mismatches = compare(expected_rows, marks_rows, result)
    report(args.out / "report.md", args, images, elapsed, per_set, per_style, mismatches, console, extra)
    (args.out / "console.log").write_text("\n".join(console) + "\n", encoding="utf-8")

    total = sum(c["questions"] for c in per_set.values())
    correct = sum(c["correct"] for c in per_set.values())
    print(f"{correct}/{total} questions correct, {len(mismatches)} mismatches, {elapsed:.1f} s")
    for line in extra:
        if line.startswith("- "):
            print(line[2:])
    print(f"report: {args.out / 'report.md'}")


if __name__ == "__main__":
    main()
