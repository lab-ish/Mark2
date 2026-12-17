"""Opens the page with some numbers of workers and counts the ones that run and the out-of-memory errors.

  python3 tools/e2e/check_memory.py [--browser firefox] [--workers 1 2 4 7] [--layout <layout>.xlsx --images <dir>]

With a layout and images, they are recognized as well, and the spreadsheet is downloaded.
"""

import argparse
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

p = argparse.ArgumentParser()
p.add_argument("--url", default=os.environ.get("MARK2_URL", "https://web/"))
p.add_argument("--browser", default="firefox")
p.add_argument("--workers", type=int, nargs="+", default=[1, 2, 3, 4, 7])
p.add_argument("--layout", type=Path)
p.add_argument("--images", type=Path)
args = p.parse_args()

with sync_playwright() as pw:
    for count in args.workers:
        browser = getattr(pw, args.browser).launch()
        page = browser.new_page(locale="en-US", ignore_https_errors=True, accept_downloads=True,
                                service_workers="block" if args.browser == "chromium" else "allow")
        # The app takes one less than the logical processors
        page.add_init_script(f"Object.defineProperty(navigator, 'hardwareConcurrency', {{ get: () => {count + 1} }})")
        log = []
        page.on("console", lambda m: log.append(m.text))
        page.goto(args.url)
        page.get_by_text("Load Layout").wait_for(timeout=120_000)
        page.locator("#workers-progress.workers-ready").wait_for(state="attached", timeout=300_000)
        ready = page.locator("#workers-progress [role=progressbar]").first.get_attribute("aria-valuenow")
        result = ""
        if args.layout:
            page.set_input_files("#layoutFileInput", str(args.layout))
            page.get_by_text("Layout file loaded.").wait_for()
            page.set_input_files("#imageFilesInput", [str(i) for i in sorted(args.images.rglob("*.*g"))])
            try:
                page.get_by_text("Start Recognition", exact=True).click()
                page.get_by_text("Download", exact=True).wait_for(timeout=300_000)
                with page.expect_download(timeout=60_000) as d:
                    page.get_by_text("Download", exact=True).click()
                result = f", recognized, {Path(d.value.path()).stat().st_size} bytes"
            except Exception as e:
                result = ", FAILED: " + str(e).split("\n")[0]
        print(f"{args.browser}, {count} workers: {ready} running, "
              f"{sum('allocate executable' in t for t in log)} executable memory, "
              f"{sum('out of memory' in t for t in log)} out of memory{result}", flush=True)
        browser.close()
