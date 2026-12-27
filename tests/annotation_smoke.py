"""Exercise real loopback HTTP servers and disposable Chromium profiles."""
import argparse
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep

from playwright.sync_api import expect, sync_playwright
import uvicorn

from zhiyu_finance.meta.ballots import Store
from zhiyu_finance.web import create_app
from zhiyu_finance.web_annotation import exercises, standalone


@contextmanager
def running(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
        def run_server():
            # Real local sockets, isolated from Playwright's Windows subprocess loop.
            asyncio.run(server.serve(sockets=[sock]), loop_factory=asyncio.SelectorEventLoop)

        thread = Thread(target=run_server, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                sleep(.025)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(5)


def check(browser, tmp, screenshots):
    errors = []
    with running(create_app("demo", annotation_db=tmp / "local.db")) as url:
        home = browser.new_page()
        home.goto(url)
        with home.expect_popup() as opened:
            home.get_by_role("link", name="人工标注").click()
        page = opened.value
        page.on("pageerror", lambda e: errors.append(str(e)))
        expect(page.locator("#count")).to_have_text("已完成 0 / 4")
        page.click("#guide")
        expect(page.locator("#rules")).to_be_visible()
        page.keyboard.press("Escape")
        page.check('[value="FAIL"]')
        page.get_by_role("button", name="引用材料 1").click()
        expect(page.locator("#reason")).to_have_value("[1] ")
        page.keyboard.insert_text("只披露了计划")
        expect(page.locator("#saved")).to_have_text("已保存")
        if screenshots:
            page.screenshot(path=screenshots / "practice.png", full_page=True)
        page.reload()
        expect(page.locator("#count")).to_have_text("已完成 1 / 4")
        page.locator("nav button").first.click()
        expect(page.locator("#reason")).to_have_value("[1] 只披露了计划")
        page.context.close()
        print("PASS sidebar, rules, automatic save, refresh")

    db = tmp / "batch.db"
    tasks = exercises()[:2]
    store = Store(db, tasks)
    first, second = store.issue(), store.issue()
    with running(standalone(db, tasks)) as url:
        a = browser.new_page(viewport={"width": 1440, "height": 900})
        b = browser.new_page(viewport={"width": 390, "height": 844})
        for page in (a, b):
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(6500)
        a.goto(url + "/annotate#invite=" + first)
        expect(a.locator("#work")).to_be_visible()
        assert first not in a.url
        b.goto(url + "/annotate")
        expect(b.locator("#login")).to_be_visible()
        b.fill("#code", second)
        b.click("#enter button")
        expect(b.locator("#work")).to_be_visible()
        assert b.evaluate("document.documentElement.scrollWidth") <= 390
        expect(a.locator("#submit")).to_be_disabled()
        a.click("#next")
        a.check('[value="PASS"]')
        a.fill("#reason", "甲的独立理由")
        a.click("#save")
        expect(a.locator("#saved")).to_have_text("已保存")
        b.reload()
        expect(b.locator("#count")).to_have_text("已完成 0 / 2")
        b.click("#next")
        expect(b.locator("#reason")).to_have_value("")
        b.check('[value="UNSURE"]')
        b.fill("#reason", "乙的独立理由")
        expect(b.locator("#saved")).to_have_text("已保存")
        if screenshots:
            b.screenshot(path=screenshots / "mobile.png", full_page=True)
        a.reload()
        expect(a.locator("#count")).to_have_text("已完成 1 / 2")
        a.route("**/api/annotation/save", lambda route: route.abort(), times=1)
        a.check('[value="FAIL"]')
        a.fill("#reason", "材料未披露进度")
        expect(a.locator("#saved")).to_have_text("未保存")
        a.click("#retry")
        expect(a.locator("#saved")).to_have_text("已保存")
        a.click("#next")
        expect(a.locator("#reason")).to_have_value("甲的独立理由")
        a.click("#submit")
        a.click("#cancel")
        assert not store.submissions()
        a.click("#submit")
        a.click("#confirm")
        expect(a.locator("#receipt")).to_be_visible()
        receipt = a.inner_text("#number")
        assert receipt == store.submissions()[0]["receipt"]
        a.reload()
        expect(a.locator("#number")).to_have_text(receipt)
        expect(a.locator('[value="FAIL"]')).to_be_disabled()
        with a.expect_download() as result:
            a.click("#download")
        data = json.loads(result.value.path().read_text(encoding="utf-8"))
        assert data["receipt"] == receipt and len(data["answers"]) == 2
        if screenshots:
            a.screenshot(path=screenshots / "receipt.png", full_page=True)
        b.reload()
        expect(b.locator("#count")).to_have_text("已完成 1 / 2")
        b.click("#next")
        expect(b.locator("#reason")).to_have_value("乙的独立理由")
        expect(b.locator("#receipt")).to_be_hidden()
        b.once("dialog", lambda dialog: dialog.accept())
        b.click("#leave")
        expect(b.locator("#login")).to_be_visible()
        b.goto(url + "/annotate#invite=" + second)
        expect(b.locator("#count")).to_have_text("已完成 1 / 2")
        b.click("#next")
        expect(b.locator("#reason")).to_have_value("乙的独立理由")
        expect(b.locator("#receipt")).to_be_hidden()
        assert len(store.submissions()) == 1
        a.context.close()
        b.context.close()
    with running(standalone(db, tasks)) as restarted:
        fresh = browser.new_page()
        fresh.goto(restarted + "/annotate#invite=" + first)
        expect(fresh.locator("#number")).to_have_text(receipt)
        expect(fresh.locator("#reason")).to_have_value("材料未披露进度")
        expect(fresh.locator("#evidence button").first).to_be_disabled()
        fresh.context.close()
        assert not errors, errors
        print("PASS invitation and code, desktop/mobile isolation, skip, failure/retry, "
              "cancel, submit, locked reload, download, logout/resume")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--chromium")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.chromium or (str(chrome) if chrome.exists() else None))
        try:
            check(browser, Path(folder), args.screenshots)
        finally:
            browser.close()
