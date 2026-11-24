"""End-to-end test of Mark2: loads the layout and images in headless Chromium, runs the recognition,
downloads the result spreadsheet, and compares it with the expected answers of tools/testdata/gen.py.

Run in the tools container (docker/compose.yaml), with the web server up (docker/mark2.sh up):
  python3 tools/e2e/run.py --layout /in/ans_sheet/<layout>.xlsx --data /data/<testdata> --out /data/<report dir>
"""

import argparse
import csv
import datetime
import os
import time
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


def run_mark2(url, layout: Path, images: list[Path], out: Path, area: int, color: int, timeout_s: int):
    """Runs one recognition in the browser and returns the path of the downloaded spreadsheet."""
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
        browser.close()
    return xlsx, elapsed, console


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


def report(path: Path, args, images, elapsed, per_set, per_style, mismatches, console):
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
    args = p.parse_args()

    with (args.data / "expected.csv").open(encoding="utf-8") as f:
        expected_rows = [r for r in csv.DictReader(f) if not args.sets or r["set"] in args.sets]
    with (args.data / "marks.csv").open(encoding="utf-8") as f:
        files = {r["file"] for r in expected_rows}
        marks_rows = [r for r in csv.DictReader(f) if r["file"] in files]
    images = [args.data / "images" / r["set"] / r["file"] for r in expected_rows]

    args.out.mkdir(parents=True, exist_ok=True)
    xlsx, elapsed, console = run_mark2(args.url, args.layout, images, args.out, args.area, args.color, args.timeout)
    result = read_result(xlsx)
    per_set, per_style, mismatches = compare(expected_rows, marks_rows, result)
    report(args.out / "report.md", args, images, elapsed, per_set, per_style, mismatches, console)
    (args.out / "console.log").write_text("\n".join(console) + "\n", encoding="utf-8")

    total = sum(c["questions"] for c in per_set.values())
    correct = sum(c["correct"] for c in per_set.values())
    print(f"{correct}/{total} questions correct, {len(mismatches)} mismatches, {elapsed:.1f} s")
    print(f"report: {args.out / 'report.md'}")


if __name__ == "__main__":
    main()
