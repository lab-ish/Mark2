"""Checks that handwritten digits (questions of type 2) can be corrected with the menu in the log image dialog,
and that the filters, the spreadsheet, the log image and the ZIP file follow.

  python3 tools/e2e/check_digits.py --out /data/<dir> [--browser firefox]
"""

import argparse
import io
import os
import sys
import zipfile
from pathlib import Path

import openpyxl
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import expect, sync_playwright

from check_corrections import CHOICES, PALE_BLUE, QUESTIONS, SCALE, Gallery, area, draw_sheet, write_layout

# Two boxes next to each other, as for a number of two digits
BOXES = [(120, 720, 30, 36), (150, 720, 30, 36)]


def write_digit_layout(path):
    write_layout(path)
    book = openpyxl.load_workbook(path)
    for n, box in enumerate(BOXES):
        book.active.append([QUESTIONS + n + 1, f"D{n + 1}", 1, 2, *box])
    book.save(path)


def draw_digits(path, digits):
    """digits: the text written in each box; more than one character is written over each other"""
    draw_sheet(path, [[1], [2], [3], [4]])
    image = Image.open(path)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(24 * SCALE)
    for (x, y, w, h), text in zip(BOXES, digits):
        draw.rectangle([v * SCALE for v in (x, y, x + w, y + h)], outline="black", width=2)
        for c in text:
            draw.text(((x + w / 2) * SCALE, (y + h / 2) * SCALE), c, fill=(40, 40, 40), font=font, anchor="mm", stroke_width=1)
    image.save(path)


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
    write_digit_layout(layout)
    sheets = {"a-read": ("2", "3"), "b-blank": ("2", "")}
    # Digits written over each other, some of which are read as uncertain
    sheets |= {f"c-over{a}{b}": ("2", a + b) for a, b in ("17", "38", "49", "56", "27", "69", "35", "04")}
    images = []
    for name, digits in sheets.items():
        images.append(data / f"{name}.png")
        draw_digits(images[-1], digits)

    with sync_playwright() as pw:
        browser = getattr(pw, args.browser).launch()
        g = Gallery(browser, args.browser, args.url, layout, images, {"width": 1280, "height": 1000})
        first, second = QUESTIONS * CHOICES, QUESTIONS * CHOICES + 1  # the boxes of the digits
        menu = g.page.locator(".mud-popover-open .mud-menu-item")

        def state(box):
            return g.rects.nth(box).get_attribute("class").split()[-1]

        def choose(box, digit):
            g.rects.nth(box).click()
            menu.get_by_text(digit, exact=True).click()
            expect(menu).to_have_count(0)

        original = g.spreadsheet(args.out / "original.xlsx")
        start = g.counts()
        g.filter("Multiple marks")
        uncertain = g.names()
        check(f"An uncertain digit to test with {uncertain}", len(uncertain) > 0)
        check("Read and blank digits", (original["a-read"][4:], original["b-blank"][5]), ([("2", None), ("3", None)], (None, 51)))

        # An uncertain digit leaves "Multiple marks"
        image = uncertain[0]
        g.open(image)
        check("Uncertain: its color", state(second), "digit-uncertain")
        g.correct_mode()
        g.page.screenshot(path=args.out / "uncertain.png")
        g.rects.nth(second).click()
        menu.first.wait_for()
        g.page.wait_for_timeout(400)
        check("Menu: 0 to 9 and blank", menu.all_text_contents(), [*map(str, range(10)), "Blank"])
        g.page.screenshot(path=args.out / "menu.png")
        item, box = menu.first.bounding_box(), g.rects.nth(second).bounding_box()
        check("Menu: next to the digit", abs(item["x"] - box["x"]) < 100 and abs(item["y"] - box["y"]) < 500)
        last = menu.last.bounding_box()
        check("Menu: in the window for a digit at the bottom of the sheet", last["y"] + last["height"] <= 1000)
        menu.get_by_text("8", exact=True).click()
        expect(menu).to_have_count(0)
        check("Uncertain: corrected, shown with a frame", (state(second), g.dialog.locator("rect.mark-frame").count()), ("digit-corrected", 1))
        check("Uncertain: numbers changed while open", g.counts(), (start[0], start[1], start[2] - 1, start[3]))
        g.close()
        check("Uncertain: not listed after closing", g.names(), uncertain[1:])

        # A blank one leaves "With blanks", and a digit made blank enters it
        g.filter("With blanks")
        blank = g.names()
        check("Blank: listed before", "b-blank" in blank and "a-read" not in blank)
        g.open("b-blank")
        g.correct_mode()
        choose(second, "5")
        check("Blank: numbers changed while open", g.counts()[3], start[3] - 1)
        g.close()
        check("Blank: not listed after closing", "b-blank" in g.names(), False)
        g.filter("All")
        g.open("a-read")
        g.correct_mode()
        choose(first, "Blank")
        g.close()
        g.filter("With blanks")
        check("Read: listed in With blanks after making it blank", "a-read" in g.names())
        g.filter("All")

        result = g.spreadsheet(args.out / "corrected.xlsx")
        want = {k: list(v) for k, v in original.items()}
        want[image][5], want["b-blank"][5], want["a-read"][4] = ("8", PALE_BLUE), ("5", PALE_BLUE), (None, PALE_BLUE)
        check("Spreadsheet: only the corrected digits changed, in pale blue", result, want)

        # The saved log images have a blue frame around the corrected digit, and none around the others
        g.open("b-blank")
        with g.page.expect_download() as d:
            g.button("Download the log image").click()
        single = Path(d.value.path()).read_bytes()
        g.close()
        with g.page.expect_download(timeout=120_000) as d:
            g.page.get_by_text("Download Log Images", exact=True).click()
        with zipfile.ZipFile(d.value.path()) as z:
            check("ZIP file: the same log image", z.read("Mark2-Log-b-blank.png") == single)
        log = Image.open(io.BytesIO(single)).convert("RGB")
        log.save(args.out / "log.png")
        (x, y, w, h), other = BOXES[1], BOXES[0]
        check("Log image: blue frame below the corrected digit", log.getpixel(((x + w // 2) * SCALE, (y + h) * SCALE + 3)), (0, 0, 255))
        check("Log image: no frame below the other digit",
              log.getpixel(((other[0] + w // 2) * SCALE, (y + h) * SCALE + 3)) != (0, 0, 255))

        # The same digit as read is not a correction; closing the menu changes nothing; the keys work after it
        g.open("a-read")
        g.correct_mode()
        choose(first, "2")
        check("Read: the same digit as read is not a correction", (state(first), g.dialog.locator("rect.mark-frame").count()), ("digit-read", 0))
        g.page.keyboard.press("ArrowRight")
        g.loaded()
        check("Keys: the next image after choosing", g.dialog.locator(".log-image-name").inner_text(), "b-blank.png")
        before = state(first), state(second)
        for how in ("clicking beside it", "Escape"):
            g.rects.nth(first).click()
            menu.first.wait_for()
            if how == "Escape":
                g.page.wait_for_timeout(500)
                g.page.keyboard.press("ArrowLeft")
                g.page.wait_for_timeout(300)
                check("Menu: the arrow keys do not change the image while it is open",
                      g.dialog.locator(".log-image-name").inner_text(), "b-blank.png")
                g.page.keyboard.press("Escape")
            else:
                g.dialog.locator(".log-image-info").click()
            expect(menu).to_have_count(0)
            g.page.wait_for_timeout(500)
            check(f"Menu: {how} closes only the menu and changes nothing",
                  g.dialog.count() == 1 and (state(first), state(second)) == before)
            if g.dialog.count() == 0:
                g.open("b-blank")
                g.correct_mode()
        g.page.keyboard.press("ArrowLeft")
        g.loaded()
        check("Keys: the previous image after closing the menu", g.dialog.locator(".log-image-name").inner_text(), "a-read.png")

        # Zoomed, and the mode off
        g.button("Show in original size").click()
        choose(second, "9")
        check("Zoomed: corrected", (state(second), g.zoomed()), ("digit-corrected", True))
        g.page.screenshot(path=args.out / "zoomed.png")
        g.undo()
        check("Undo: as read", state(second), "digit-read")
        g.correct_mode(False)
        box = g.rects.nth(second).bounding_box()
        g.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        expect(g.dialog.locator(".log-image-zoomed")).to_have_count(0)
        check("Mode off: no menu", menu.count(), 0)
        g.page.keyboard.press("Escape")
        g.dialog.wait_for(state="detached")
        check("Keys: Escape closes the dialog without the menu", True)
        check("No page errors", g.errors, [])
        browser.close()

    print("Result:", f"FAIL ({len(failed)})" if failed else "PASS")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
