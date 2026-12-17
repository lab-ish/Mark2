"""Checks the correction mode of the log image dialog, and that the labels and the filters of the gallery
follow the corrected answers. The layout and the images are drawn here, with few questions, so that an
image can enter and leave each filter with a few clicks.

  python3 tools/e2e/check_corrections.py --out /data/<dir> [--browser firefox]
"""

import argparse
import os
import re
import sys
from pathlib import Path

import openpyxl
from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

QUESTIONS, CHOICES, SCALE = 4, 4, 2
PALE_BLUE = 44


def area(question, choice):
    return 120 + choice * 40, 200 + question * 60, 12, 16


def write_layout(path):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["no", None, "page", "type"] + [v for c in range(CHOICES) for v in (c + 1, None, None, None)])
    sheet.append([None] * 4 + ["position", None, "size", None] * CHOICES)
    sheet.append([None] * 4 + ["x", "y", "x", "y"] * CHOICES)
    for q in range(QUESTIONS):
        sheet.append([q + 1, f"Q{q + 1}", 1, 1] + [v for c in range(CHOICES) for v in area(q, c)])
    book.save(path)


def draw_sheet(path, answers, squares=True):
    """answers: the marked choices (1-) of each question"""
    image = Image.new("RGB", (595 * SCALE, 842 * SCALE), "white")
    draw = ImageDraw.Draw(image)
    if squares:
        for x in (0.14, 0.83):
            for y in (0.03, 0.95):
                left, top = 595 * x, 842 * y
                draw.rectangle([v * SCALE for v in (left, top, left + 595 * 0.03, top + 842 * 0.02)], fill="black")
    for q, marked in enumerate(answers):
        for c in range(CHOICES):
            x, y, w, h = area(q, c)
            draw.ellipse([v * SCALE for v in (x, y, x + w, y + h)], outline="black",
                         fill=(50, 50, 50) if c + 1 in marked else None)
    image.save(path)


class Gallery:
    def __init__(self, browser, name, url, layout, images, viewport):
        self.page = browser.new_page(locale="en-US", viewport=viewport, accept_downloads=True, ignore_https_errors=True,
                                     service_workers="block" if name == "chromium" else "allow")
        self.errors = []
        # The app registers its service worker, which is blocked in Chromium (see run.py)
        self.page.on("pageerror", lambda e: "reading 'active'" in str(e) or self.errors.append(str(e)))
        page = self.page
        page.goto(url)
        page.get_by_text("Load Layout").wait_for(timeout=120_000)
        page.set_input_files("#layoutFileInput", str(layout))
        page.get_by_text("Layout file loaded.").wait_for()
        page.set_input_files("#imageFilesInput", [str(i) for i in images])
        page.get_by_text("Start Recognition", exact=True).click()
        page.get_by_text("Download", exact=True).wait_for(timeout=120_000)
        self.dialog = page.locator(".mud-dialog")
        self.rects = self.dialog.locator("rect.mark-box")

    def counts(self):
        """The numbers of all, error, multiple and blank images on the chips"""
        return tuple(int(t.split()[-1]) for t in self.page.locator("#gallery .mud-chip").all_text_contents())

    def names(self):
        return [Path(t).stem for t in self.page.locator("#gallery .gallery-name").all_text_contents()]

    def labels(self, name):
        item = self.page.locator(f'#gallery .gallery-item[title^="{name}."] .gallery-labels')
        return re.sub(r"\s+", " ", item.inner_text()).strip()

    def filter(self, name):
        self.page.locator("#gallery .mud-chip").get_by_text(name).click()

    def open(self, name):
        self.page.locator(f'#gallery .gallery-item[title^="{name}."]').click()
        self.loaded()

    def loaded(self):
        expect(self.button("Download the log image")).to_be_enabled(timeout=60_000)

    def button(self, name):
        return self.dialog.get_by_role("button", name=name, exact=True)

    def correct_mode(self, on=True):
        button = self.button("Correct the answers by clicking the boxes")
        if (button.get_attribute("aria-pressed") == "true") != on:
            button.click()
        expect(button).to_have_attribute("aria-pressed", "true" if on else "false")

    def click(self, question, *values):
        for value in values:
            self.rects.nth((question - 1) * CHOICES + value - 1).click()

    def state(self, question, value):
        return self.rects.nth((question - 1) * CHOICES + value - 1).get_attribute("class").split()[-1]

    def position(self):
        return self.dialog.locator(".log-image-actions").inner_text().strip()

    def undo(self):
        self.button("Undo all the corrections of this image").click()

    def zoomed(self):
        return self.dialog.locator(".log-image-zoomed").count() == 1

    def close(self):
        self.dialog.locator(".mud-button-close").click()
        self.dialog.wait_for(state="detached")

    def spreadsheet(self, path):
        with self.page.expect_download() as d:
            self.page.get_by_text("Download", exact=True).click()
        d.value.save_as(path)
        sheet = openpyxl.load_workbook(path).worksheets[0]
        return {Path(r[1].value).stem: [(None if c.value is None else str(c.value), c.fill.fgColor.indexed if c.fill.fill_type else None)
                                       for c in r[2:]] for r in sheet.iter_rows(min_row=3)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default=os.environ.get("MARK2_URL", "https://web/"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--browser", choices=["chromium", "firefox"], default="chromium")
    args = p.parse_args()
    data = args.out / "data"
    data.mkdir(parents=True, exist_ok=True)

    failed = []

    def check(name, got, want=True):
        if got != want:
            failed.append(name)
        print(f"[{'x' if got == want else ' '}] {name}" + ("" if got == want else f": {got}, not {want}"), flush=True)

    layout = data / "layout.xlsx"
    write_layout(layout)
    sheets = {"a-multiple": [[1, 2], [2], [3], [4]], "b-multiple": [[1, 3], [2], [3], [4]],
              "c-blank": [[], [2], [3], [4]], "d-blank": [[1], [2], [3], []], "g-good": [[1], [2], [3], [4]]}
    images = []
    for name, answers in sheets.items():
        draw_sheet(data / f"{name}.png", answers)
        images.append(data / f"{name}.png")
    draw_sheet(data / "e-error.png", [[1], [2], [3], [4]], squares=False)
    (data / "f-error.png").write_bytes(b"not an image")
    images += [data / "e-error.png", data / "f-error.png"]

    with sync_playwright() as pw:
        browser = getattr(pw, args.browser).launch()
        g = Gallery(browser, args.browser, args.url, layout, images, {"width": 1280, "height": 900})
        start = (7, 2, 2, 2)
        check("As recognized: all, error, multiple, blank", g.counts(), start)
        original = g.spreadsheet(args.out / "original.xlsx")

        # Filter, image, clicks (question, values), numbers after it, filter that it enters, labels
        for filter_, image, clicks, after, target, labels in [
            ("Multiple marks", "a-multiple", [(1, 2)], (7, 2, 1, 2), None, "Corrected 1"),
            ("Multiple marks", "b-multiple", [(1, 1, 3)], (7, 2, 1, 3), "With blanks", "Blank 1 Corrected 1"),
            ("With blanks", "c-blank", [(1, 4)], (7, 2, 2, 1), None, "Corrected 1"),
            ("With blanks", "d-blank", [(4, 1, 2)], (7, 2, 3, 1), "Multiple marks", "Multiple marks 1 Corrected 1"),
        ]:
            title = f"{filter_}, {image} -> {target or 'no filter'}"
            g.filter(filter_)
            names = g.names()
            check(f"{title}: listed before", image in names and len(names) == 2)
            g.open(image)
            position = g.position()
            g.correct_mode()
            for question, *values in clicks:
                g.click(question, *values)
            check(f"{title}: numbers changed while open", g.counts(), after)
            check(f"{title}: position and images kept while open", (g.position(), g.names()), (position, names))
            # It can be reached again from the other image
            key, back = ("ArrowRight", "ArrowLeft") if position.startswith("1") else ("ArrowLeft", "ArrowRight")
            g.page.keyboard.press(key), g.loaded(), g.page.keyboard.press(back), g.loaded()
            check(f"{title}: still there after moving", g.dialog.locator(".log-image-name").inner_text(), f"{image}.png")
            g.close()
            check(f"{title}: not listed after closing", g.names(), [n for n in names if n != image])
            if target:
                g.filter(target)
                check(f"{title}: listed in the other filter", image in g.names())
            g.filter("All")
            check(f"{title}: labels", g.labels(image), labels)
            g.open(image)
            g.correct_mode()
            g.undo()
            check(f"{title}: numbers as before after undoing", g.counts(), start)
            g.close()
            g.filter(filter_)
            check(f"{title}: listed again after undoing", g.names(), names)

        # The last images of a filter
        for filter_, edits, numbers in [("Multiple marks", [("a-multiple", 1, 2), ("b-multiple", 1, 3)], (7, 2, 0, 2)),
                                        ("With blanks", [("c-blank", 1, 1), ("d-blank", 4, 4)], (7, 2, 0, 0))]:
            g.filter(filter_)
            for image, question, value in edits:
                g.open(image)
                g.correct_mode()
                g.click(question, value)
                g.close()
            check(f"{filter_}: all corrected", (g.counts(), g.names()), (numbers, []))
            check(f"{filter_}: no images shown", g.page.locator("#gallery").get_by_text("No images").is_visible())
            g.page.screenshot(path=args.out / f"empty-{filter_.split()[0].lower()}.png")
            g.filter("All")
            check(f"{filter_}: all the images are still there", len(g.names()), 7)

        result = g.spreadsheet(args.out / "corrected.xlsx")
        want = {k: list(v) for k, v in original.items()}
        for image, question, value in [("a-multiple", 1, "1"), ("b-multiple", 1, "1"), ("c-blank", 1, "1"), ("d-blank", 4, "4")]:
            want[image][question - 1] = (value, PALE_BLUE)
        check("Spreadsheet: only the corrected answers changed, in pale blue", result, want)

        # Images that could not be recognized
        g.filter("Error")
        before = g.counts()
        g.open("e-error")
        g.correct_mode()
        for image in ("e-error", "f-error"):
            check(f"{image}: no boxes and a message", (g.rects.count(), g.dialog.get_by_text("It cannot be corrected here.").count()), (0, 1))
            g.dialog.locator(".log-image-view img").click()
            check(f"{image}: nothing changes", (g.counts(), g.zoomed()), (before, False))
            if image == "e-error":
                g.page.screenshot(path=args.out / "error.png")
                g.page.keyboard.press("ArrowRight")
                g.loaded()
        g.close()
        check("Error: still listed", g.names(), ["e-error", "f-error"])

        # The mode, the zoom and the keys
        g.filter("All")
        g.open("a-multiple")
        check("Mode: off when opened", g.button("Correct the answers by clicking the boxes").get_attribute("aria-pressed"), "false")
        check("Mode: no undo button while off", g.button("Undo all the corrections of this image").count(), 0)
        box = g.rects.first.bounding_box()
        center = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        numbers, state = g.counts(), g.state(1, 1)
        g.page.mouse.click(*center)
        expect(g.dialog.locator(".log-image-zoomed")).to_have_count(1)
        check("Mode off: clicking a box zooms and corrects nothing", (g.counts(), g.state(1, 1)), (numbers, state))
        g.correct_mode()
        check("Mode on while zoomed: still zoomed", g.zoomed())
        g.page.wait_for_timeout(500)
        check("Mode on: the button is filled while the pointer is over it",
              g.button("Correct the answers by clicking the boxes").evaluate("b => getComputedStyle(b).backgroundColor"),
              g.button("Next image").evaluate("b => getComputedStyle(b).backgroundColor"))
        g.click(2, 1)
        check("Zoomed: a mark is added", g.state(2, 1), "mark-added")
        g.page.screenshot(path=args.out / "zoomed.png")
        g.click(2, 1)
        check("Zoomed: clicking again takes it back", g.state(2, 1), "mark-unmarked")
        check("Zoomed: not changed by correcting", g.zoomed())
        g.button("Show the whole image").click()
        check("Whole image: shown with the button", g.zoomed(), False)
        g.click(2, 1)
        g.page.locator(".log-image-sheet img").click(position={"x": 5, "y": 5})
        check("Whole image: a mark is added, and clicking beside the boxes does not zoom",
              (g.state(2, 1), g.zoomed()), ("mark-added", False))
        g.page.keyboard.press("ArrowRight")
        g.loaded()
        check("Keys: the next image, still correcting",
              (g.dialog.locator(".log-image-name").inner_text(),
               g.button("Correct the answers by clicking the boxes").get_attribute("aria-pressed")), ("b-multiple.png", "true"))
        g.correct_mode(False)
        g.page.locator(".log-image-sheet img").click(position={"x": 200, "y": 200})
        expect(g.dialog.locator(".log-image-zoomed")).to_have_count(1)
        check("Mode off again: clicking zooms", True)
        g.close()

        # The boxes are on the marks, whatever the shape of the window
        for width, height in ((1280, 900), (1600, 600), (500, 1000)):
            g.page.set_viewport_size({"width": width, "height": height})
            g.open("g-good")
            for zoom in (False, True):
                if zoom:
                    g.button("Show in original size").click()
                    expect(g.dialog.locator(".log-image-zoomed")).to_have_count(1)
                off = g.page.evaluate("""([areas, w, h]) => {
                    const i = document.querySelector('.log-image-sheet img').getBoundingClientRect();
                    const s = Math.min(i.width / w, i.height / h);
                    const left = i.left + (i.width - w * s) / 2, top = i.top + (i.height - h * s) / 2;
                    return Math.max(...[...document.querySelectorAll('rect.mark-box')].map((r, n) => {
                        const b = r.getBoundingClientRect(), [x, y] = areas[n];
                        return Math.max(Math.abs(b.left - left - x * s), Math.abs(b.top - top - y * s)) / s;
                    }));
                }""", [[[v * SCALE for v in area(q, c)] for q in range(QUESTIONS) for c in range(CHOICES)], 595 * SCALE, 842 * SCALE])
                check(f"{width}x{height}, {'original size' if zoom else 'whole image'}: boxes within 3 pixels of the image "
                      f"({off:.1f})", off < 3)
                g.page.screenshot(path=args.out / f"{width}x{height}-{'zoom' if zoom else 'whole'}.png")
            g.close()
        check("No page errors", g.errors, [])
        g.page.close()

        # More than one page of images (48 on a page)
        images = []
        for n in range(49):
            images.append(data / f"p-{n + 1:02}.png")
            draw_sheet(images[-1], [[1, 2], [2], [3], [4]])
        g = Gallery(browser, args.browser, args.url, layout, images, {"width": 1280, "height": 900})
        pager = g.page.locator("#gallery .mud-pagination").first
        pager.get_by_text("2", exact=True).click()
        check("Pages: the last image on page 2", g.names(), ["p-49"])
        g.open("p-49")
        g.correct_mode()
        g.click(3, 1)
        g.close()
        check("All: still on page 2 after correcting", g.names(), ["p-49"])
        g.filter("Multiple marks")
        pager.get_by_text("2", exact=True).click()
        g.open("p-49")
        g.correct_mode()
        g.undo()
        g.click(1, 2)
        check("Multiple marks: still on page 2 while open", g.names(), ["p-49"])
        g.close()
        check("Multiple marks: page 1 after page 2 is gone", (len(g.names()), g.names()[0]), (48, "p-01"))
        check("Multiple marks: no pager for one page", g.page.locator("#gallery .mud-pagination").count(), 0)
        check("No page errors with many images", g.errors, [])
        browser.close()

    print("Result:", f"FAIL ({len(failed)})" if failed else "PASS")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
