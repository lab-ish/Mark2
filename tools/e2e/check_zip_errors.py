"""Checks the ZIP file of the result images when something goes wrong:
- images that cannot be decoded, and images with the same name except for the extension or the case
- no worker can run: no file is saved and the number of images is shown
- the file cannot be written: the error is shown and the page can be used again

  python3 tools/e2e/check_zip_errors.py --layout <layout>.xlsx --image <image> --out /data/<dir>
"""

import argparse
import io
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

from PIL import Image
from playwright.sync_api import expect, sync_playwright

# Keeps the workers of the page, so that they can be made to fail later
KEEP_WORKERS = """
window.keptWorkers = [];
window.Worker = class extends Worker {
    constructor(...args) {
        super(...args);
        window.keptWorkers.push(this);
    }
};
"""


def recognize(browser, url, layout, images):
    page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 1600}, accept_downloads=True,
                            ignore_https_errors=True, service_workers="block")
    page.add_init_script(KEEP_WORKERS)
    page.goto(url)
    page.get_by_text("Load Layout").wait_for(timeout=120_000)
    page.set_input_files("#layoutFileInput", str(layout))
    page.get_by_text("Layout file loaded.").wait_for()
    page.set_input_files("#imageFilesInput", [str(i) for i in images])
    page.get_by_text("Start Recognition", exact=True).click()
    page.get_by_text("Download", exact=True).wait_for(timeout=120_000)
    return page


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default=os.environ.get("MARK2_URL", "https://web/"))
    p.add_argument("--layout", type=Path, required=True)
    p.add_argument("--image", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()

    source = args.out / "images"
    source.mkdir(parents=True, exist_ok=True)
    png, jpg, upper, broken = (source / n for n in ("a.png", "a.jpg", "A.bmp", "broken.png"))
    image = Image.open(args.image).convert("RGB")
    image.save(png), image.save(jpg), image.save(upper)
    broken.write_bytes(b"not an image")
    images = [png, jpg, upper, broken]
    ok = True

    def check(name, passed, detail=""):
        nonlocal ok
        ok &= bool(passed)
        print(f"[{'x' if passed else ' '}] {name} {detail}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        page = recognize(browser, args.url, args.layout, images)
        with page.expect_download(timeout=120_000) as d:
            page.get_by_text("Download Log Images", exact=True).click()
        path = args.out / "names.zip"
        d.value.save_as(path)
        with zipfile.ZipFile(path) as z:
            names = sorted(z.namelist())
            sizes = {n: Image.open(io.BytesIO(z.read(n))).size for n in names}
            check("ZIP file is valid", z.testzip() is None)
        check("One entry per image, unique without the case",
              len(names) == 4 and len({n.lower() for n in names}) == 4, names)
        check("The image that cannot be decoded is included", "Mark2-Log-broken.png" in names, sizes)
        page.close()

        # Every worker fails and no other one can start
        page = recognize(browser, args.url, args.layout, images)
        downloads = []
        page.on("download", lambda d: downloads.append(d))
        page.route(re.compile("dotnet-web-worker.js"), lambda r: r.abort())
        page.evaluate("""() => {
            for (const w of keptWorkers) {
                w.postMessage = () => setTimeout(() => w.dispatchEvent(new ErrorEvent('error', { message: 'stopped by the test' })), 10);
            }
        }""")
        page.get_by_text("Download Log Images", exact=True).click()
        page.locator(".mud-snackbar").get_by_text("4 log images could not be created.").wait_for(timeout=300_000)
        page.get_by_text("Download Log Images", exact=True).wait_for()
        check("No worker: the number is shown and no file is saved", not downloads, len(downloads))
        page.screenshot(path=args.out / "no-worker.png")
        page.close()

        page = recognize(browser, args.url, args.layout, images)
        downloads.clear()
        page.on("download", lambda d: downloads.append(d))
        page.evaluate("() => { window.BlobWriterAppend = () => { throw new Error('disk full'); }; }")
        page.get_by_text("Download Log Images", exact=True).click()
        page.locator(".mud-snackbar").get_by_text("disk full").wait_for(timeout=120_000)
        page.get_by_text("Download Log Images", exact=True).wait_for()
        check("Write error: shown and no file is saved", not downloads, len(downloads))
        expect(page.locator("label[for=imageFilesInput]")).to_be_visible()
        check("Write error: images can be loaded again", True)
        page.screenshot(path=args.out / "write-error.png")
        browser.close()

    shutil.rmtree(source)
    print("Result:", "PASS" if ok else "FAIL")
    sys.exit(not ok)


if __name__ == "__main__":
    main()
