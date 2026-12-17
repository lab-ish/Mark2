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
from playwright.sync_api import expect, sync_playwright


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


BROWSER = "chromium"
WORKERS = None


def run_mark2(url, layout: Path, images: list[Path], out: Path, area: int, color: int, timeout_s: int, after=None):
    """Runs one recognition in the browser and returns the path of the downloaded spreadsheet.
    after(page, xlsx) runs more checks on the result page and returns lines for the report."""
    console = []
    with sync_playwright() as p:
        browser = getattr(p, BROWSER).launch()
        page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 2000}, accept_downloads=True,
                                # The test server uses a self-signed certificate (docker/mark2.sh cert)
                                ignore_https_errors=True,
                                # Headless Chromium never finishes the recognition when the service worker
                                # controls the page (also on upstream's site; the usual Chrome is fine)
                                service_workers="block" if BROWSER == "chromium" else "allow")
        page.on("console", lambda m: console.append(f"[{m.type}] {m.text}"))
        page.on("pageerror", lambda e: console.append(f"[pageerror] {e}"))

        if WORKERS:
            # The app takes one less than the logical processors
            page.add_init_script(f"Object.defineProperty(navigator, 'hardwareConcurrency', {{ get: () => {WORKERS + 1} }})")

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
    - the first images are the same bytes as the single download from the dialog of the gallery
    - the spreadsheet downloaded again is the same (saving the images does not change the answers)"""
    from PIL import Image

    lines = ["", "## Result images (ZIP)", ""]
    ok = True

    start = time.monotonic()
    button = page.get_by_text("Download Log Images", exact=True)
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

    # The single download of the first images, going to the next one with the arrow key in the dialog
    order = sorted(images, key=lambda i: natural_key(i.name))
    same = []
    for n, image in enumerate(order[:samples]):
        if n == 0:
            open_log_image(page, image.name)
        else:
            page.keyboard.press("ArrowRight")
        page.locator(".log-image-name").get_by_text(image.name, exact=True).wait_for()
        name, single = download_log_image(page, timeout_s)
        same.append(name == f"Mark2-Log-{image.stem}.png" and entries.get(name) == single)
    ok &= check(lines, f"Same bytes as the single download (first {len(same)})", all(same), f"{same}")
    close_dialog(page)

    with page.expect_download() as d:
        page.get_by_text("Download", exact=True).click()
    again = out / ("again-" + d.value.suggested_filename)
    d.value.save_as(again)
    ok &= check(lines, "Spreadsheet unchanged after saving the images", read_result(again) == read_result(xlsx), "")

    lines.insert(3, f"- Result: {'PASS' if ok else 'FAIL'}")
    return lines


def open_log_image(page, name):
    """Opens the dialog of an image on the page of the gallery that is shown."""
    page.locator(f'#gallery .gallery-item[title="{name}"]').click()
    page.locator(".log-image-name").get_by_text(name, exact=True).wait_for()


def close_dialog(page):
    page.keyboard.press("Escape")
    page.locator(".mud-dialog").wait_for(state="detached")


def download_log_image(page, timeout_s):
    """Downloads the log image shown in the dialog; returns its file name and bytes."""
    # The button is enabled when the log image has been created
    download = page.locator(".mud-dialog").get_by_role("button", name="Download the log image", exact=True)
    expect(download).to_be_enabled(timeout=timeout_s * 1000)
    with page.expect_download() as d:
        download.click()
    return d.value.suggested_filename, Path(d.value.path()).read_bytes()


def download_result(page, out: Path, prefix: str):
    """Downloads the result spreadsheet again; returns its path."""
    with page.expect_download() as d:
        page.get_by_text("Download", exact=True).click()
    path = out / (prefix + d.value.suggested_filename)
    d.value.save_as(path)
    return path


def read_fills(xlsx: Path) -> dict[str, list]:
    """Reads the fill colors (indexed) of the answer cells: file name -> color of each question."""
    sheet = openpyxl.load_workbook(xlsx).worksheets[0]
    fills = {}
    for row in sheet.iter_rows(min_row=3):
        if row[1].value is None:
            continue
        fills[row[1].value] = [c.fill.fgColor.indexed if c.fill.fill_type else None for c in row[2:]]
    return fills


PALE_BLUE = 44  # the color of a corrected cell (Survey.PaleBlue)


def check_corrections(page, out: Path, xlsx: Path, layout: Path, expected_rows, images: list[Path], timeout_s: int):
    """Step 2: corrects the answers of the first image read wrong by clicking the boxes on its log image and checks
    the spreadsheet, the log image, the ZIP file, undoing the corrections and recognizing again."""
    import sys

    import numpy as np
    from PIL import Image

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "testdata"))
    from gen import load_layout

    lines = ["", "## Manual correction", ""]
    ok = True
    dialog = page.locator(".mud-dialog")
    rects = dialog.locator("rect.mark-box")
    mode = dialog.get_by_role("button", name="Correct the answers by clicking the boxes", exact=True)

    # The boxes are in the order of the questions and their areas (type 1 only)
    questions = load_layout(layout)
    box_index = {}
    for q, question in enumerate(questions):
        if question.type == 1:
            for area in question.areas:
                box_index[(q, area.value)] = len(box_index)

    def values(answer):
        return set(filter(None, answer.split(";")))

    original = read_result(xlsx)
    original_fills = read_fills(xlsx)
    answers = {r["file"]: [r[k] for k in r if k.startswith("q")] for r in expected_rows}
    # The first image with a question read wrong
    first = next(i.name for i in sorted(images, key=lambda i: natural_key(i.name))
                 if any(values(a) != values(b) for a, b in zip(answers[i.name], original[i.name])))
    expected, recognized = answers[first], original[first]
    open_log_image(page, first)
    mode.click()
    expect(rects).to_have_count(len(box_index), timeout=60_000)
    _, original_log = download_log_image(page, timeout_s)

    def click(q, value):
        rects.nth(box_index[(q, value)]).click()

    def box(q, value):
        r = rects.nth(box_index[(q, value)])
        return [int(r.get_attribute(a)) for a in ("x", "y", "width", "height")]

    def wait_corrected(count):
        label = dialog.locator(".result-label-corrected")
        if count:
            expect(label).to_have_text(f"Corrected {count}", timeout=timeout_s * 1000)
        else:
            expect(label).to_have_count(0, timeout=timeout_s * 1000)

    # Fix every question read wrong, and add a mark to one question read right
    wrong = [q for q in range(len(expected)) if values(expected[q]) != values(recognized[q])]
    def differences(q):
        return [int(v) for v in sorted(values(expected[q]) ^ values(recognized[q]), key=int)]

    def state(q, value):
        return rects.nth(box_index[(q, value)]).get_attribute("class").split()[-1]

    # The first click shows at once on the page, without rendering the image again
    q0, v0 = wrong[0], differences(wrong[0])[0]
    state0 = state(q0, v0)
    start = time.monotonic()
    click(q0, v0)
    expect(rects.nth(box_index[(q0, v0)])).not_to_have_class(re.compile(rf"\b{state0}\b"), timeout=2000)
    lines.append(f"- First click shown in {time.monotonic() - start:.2f} s ({state0} -> {state(q0, v0)})")

    removed, added_marks = [], []
    for q in wrong:
        for value in differences(q):
            if (q, value) != (q0, v0):
                click(q, value)
            (removed if str(value) in values(recognized[q]) else added_marks).append((q, value))
    # When all of them were read wrong, the mark is added to one that has just been fixed, but not to the same box
    q_add, v_add = next((q, a.value) for q in sorted(range(len(expected)), key=lambda q: q in wrong)
                        if questions[q].type == 1 and len(values(expected[q])) == 1
                        for a in questions[q].areas if str(a.value) not in values(expected[q]) | values(recognized[q]))
    click(q_add, v_add)
    added = (q_add, v_add)
    added_marks.append(added)
    corrected = set(wrong) | {q_add}
    wait_corrected(len(corrected))
    ok &= check(lines, f"Display: {len(corrected)} corrected questions", True, "")
    ok &= check(lines, "Display: blue fill for the added marks, blue frame for the removed marks",
                all(state(*m) == "mark-added" for m in added_marks) and all(state(*m) == "mark-removed" for m in removed)
                and dialog.locator("rect.mark-frame").count() == len(removed), "")
    lines.append(f"- Image: {first}; fixed {len(wrong)} questions read wrong ({len(removed)} marks removed), "
                 f"added a mark to question {q_add + 1}")

    # The spreadsheet has the corrected answers in pale blue, and the rest as before
    close_dialog(page)
    result_path = download_result(page, out, "corrected-")
    result, fills = read_result(result_path), read_fills(result_path)
    want = list(expected)
    want[q_add] = ";".join(str(a.value) for a in questions[q_add].areas
                           if str(a.value) in values(expected[q_add]) | {str(v_add)})
    ok &= check(lines, "Spreadsheet: the corrected answers", result[first] == want,
                f"{[(q + 1, a, b) for q, (a, b) in enumerate(zip(result[first], want)) if a != b][:5]}")
    ok &= check(lines, "Spreadsheet: corrected cells pale blue, other cells as before",
                all((fills[first][q] == PALE_BLUE) if q in corrected else (fills[first][q] == original_fills[first][q])
                    for q in range(len(expected))), "")
    ok &= check(lines, "Spreadsheet: the other images unchanged",
                all(result[f] == original[f] and fills[f] == original_fills[f] for f in original if f != first), "")

    # The log image: blue for the added mark, no color for the removed marks, the same elsewhere
    open_log_image(page, first)
    mode.click()
    expect(rects).to_have_count(len(box_index), timeout=60_000)
    name, corrected_log = download_log_image(page, timeout_s)
    before = np.asarray(Image.open(io.BytesIO(original_log)).convert("RGB")).astype(int)
    after = np.asarray(Image.open(io.BytesIO(corrected_log)).convert("RGB")).astype(int)

    def center(img, q, value):
        x, y, w, h = box(q, value)
        return img[y + h // 2, x + w // 2]

    r, g, b = center(after, *added)
    r0, g0, b0 = center(before, *added)
    ok &= check(lines, "Log image: the added mark is blue (it was red)", b > r + 50 and b > g + 50 and r0 > b0 + 50,
                f"before {r0, g0, b0}, after {r, g, b}")
    tinted = [tuple(center(after, q, v)) for q, v in removed if max(center(after, q, v)) - min(center(after, q, v)) > 30]
    ok &= check(lines, f"Log image: the removed marks are not colored ({len(removed)})", removed and not tinted,
                f"{tinted[:5]}")
    # The removed marks have an opaque blue frame of FrameWidth = max(3, min(w, h) / 3) around the box
    def frame_width(w, h):
        return max(3, min(w, h) // 3)

    not_framed = []
    for q, v in removed:
        x, y, w, h = box(q, v)
        t = frame_width(w, h)
        ring = np.zeros(after.shape[:2], bool)
        ring[max(y - t, 0):y + h + t, max(x - t, 0):x + w + t] = True
        ring[y:y + h, x:x + w] = False
        if not (after[ring] == (0, 0, 255)).all():
            not_framed.append((q, v))
    ok &= check(lines, f"Log image: an opaque blue frame around the removed marks ({len(removed)})",
                removed and not not_framed, f"{not_framed[:5]}")
    inside = np.zeros(before.shape[:2], bool)
    for q in corrected:
        for area in questions[q].areas:
            x, y, w, h = box(q, area.value)
            t = frame_width(w, h) if (q, area.value) in removed else 0
            inside[max(y - t, 0):y + h + t, max(x - t, 0):x + w + t] = True
    changed = (before != after).any(axis=2)
    ok &= check(lines, "Log image: only the boxes of the corrected questions changed", not (changed & ~inside).any(),
                f"{int((changed & ~inside).sum())} pixels outside")
    Image.open(io.BytesIO(corrected_log)).save(out / f"corrected-{name}")

    # The ZIP file has the corrected log image
    close_dialog(page)
    with page.expect_download(timeout=timeout_s * 1000) as d:
        page.get_by_text("Download Log Images", exact=True).click()
    with zipfile.ZipFile(Path(d.value.path())) as z:
        ok &= check(lines, "ZIP file: the corrected log image", z.read(name) == corrected_log, "")
    page.get_by_text("Download Log Images", exact=True).wait_for(timeout=timeout_s * 1000)

    # Clicking the added mark again takes it back
    open_log_image(page, first)
    mode.click()
    click(*added)
    wait_corrected(len(wrong))
    close_dialog(page)
    result_path = download_result(page, out, "unclicked-")
    result, fills = read_result(result_path), read_fills(result_path)
    ok &= check(lines, "Clicking again: the answer and the color as recognized",
                result[first] == expected and (fills[first][q_add] == PALE_BLUE) == (q_add in wrong), "")

    # Undoing the corrections of the image
    open_log_image(page, first)
    mode.click()
    dialog.get_by_role("button", name="Undo all the corrections of this image", exact=True).click()
    wait_corrected(0)
    ok &= check(lines, "Undo: the log image as recognized", download_log_image(page, timeout_s)[1] == original_log, "")
    close_dialog(page)
    result_path = download_result(page, out, "undone-")
    ok &= check(lines, "Undo: the spreadsheet as recognized",
                read_result(result_path) == original and read_fills(result_path) == original_fills, "")

    # Recognizing again asks first, and drops the corrections
    open_log_image(page, first)
    mode.click()
    click(wrong[0], differences(wrong[0])[0])
    wait_corrected(1)
    close_dialog(page)
    in_gallery = page.locator("#gallery .result-label-corrected")
    expect(in_gallery).to_have_text("Corrected 1")
    page.get_by_text("Start Recognition", exact=True).click()
    expect(dialog).to_contain_text("will be lost")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    expect(in_gallery).to_have_text("Corrected 1")
    ok &= check(lines, "Recognizing again: canceled, the corrections kept", True, "")
    page.get_by_text("Start Recognition", exact=True).click()
    dialog.get_by_role("button", name="Start Recognition").click()
    expect(page.get_by_text("Download", exact=True)).to_be_hidden()
    page.get_by_text("Download", exact=True).wait_for(timeout=timeout_s * 1000)
    expect(in_gallery).to_have_count(0)
    result_path = download_result(page, out, "again-")
    ok &= check(lines, "Recognizing again: confirmed, the spreadsheet as recognized",
                read_result(result_path) == original and read_fills(result_path) == original_fills, "")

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
        f"- URL: {args.url} ({args.browser})",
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
    p.add_argument("--corrections", action="store_true",
                   help="also correct the answers of the first image read wrong by hand and check them (Step 2); "
                        "an image needs a question read wrong, e.g. --sets erased")
    p.add_argument("--browser", choices=["chromium", "firefox"], default="chromium")
    p.add_argument("--workers", type=int, help="number of workers (default: the one of the app). "
                   "A Release build runs out of memory for code in Firefox with more than a few (check_memory.py)")
    args = p.parse_args()
    global BROWSER, WORKERS
    BROWSER, WORKERS = args.browser, args.workers

    with (args.data / "expected.csv").open(encoding="utf-8") as f:
        expected_rows = [r for r in csv.DictReader(f) if not args.sets or r["set"] in args.sets]
    with (args.data / "marks.csv").open(encoding="utf-8") as f:
        files = {r["file"] for r in expected_rows}
        marks_rows = [r for r in csv.DictReader(f) if r["file"] in files]
    images = [args.data / "images" / r["set"] / r["file"] for r in expected_rows]

    args.out.mkdir(parents=True, exist_ok=True)
    def after(page, xlsx):
        lines = []
        if args.logs:
            lines += check_log_images(page, args.out, xlsx, images, args.log_samples, args.timeout)
        if args.corrections:
            lines += check_corrections(page, args.out, xlsx, args.layout, expected_rows, images, args.timeout)
        return lines

    xlsx, elapsed, console, extra = run_mark2(args.url, args.layout, images, args.out, args.area, args.color,
                                              args.timeout, after if args.logs or args.corrections else None)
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
