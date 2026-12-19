"""Optional end-to-end checks against a running demo. Requires Playwright Chromium."""
import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def check_onboarding(browser, url, width, height):
    """Exercise the first-run UI with mock endpoints and no real credentials."""
    page = browser.new_page(viewport={"width": width, "height": height})
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/status", lambda route: route.fulfill(json={
        "synthetic": False, "articles": 0, "dates": [], "mode": "snapshot", "timezone": "UTC+8",
    }))
    state = dict(enabled=True, configured=False, can_save=True, direct=True,
                 auto=False, interval=60, result="idle", running=False, verifying=False)
    page.route("**/api/sync", lambda route: route.fulfill(json=state))

    def save(route):
        assert route.request.post_data_json == {"token": "synthetic-test-value"}
        state.update(configured=True, token_source="stored")
        route.fulfill(json=state)

    page.route("**/api/sync/token", save)
    page.goto(url)
    expect(page.locator("#sync-settings")).not_to_have_attribute("hidden", "")
    page.get_by_role("button", name="查看接入步骤").click()
    page.get_by_role("button", name="打开数据概览").click()
    page.get_by_role("button", name="配置 Token", exact=True).click()
    expect(page.get_by_text("金十官方平台", exact=True)).to_have_attribute("href", "https://mcp.jin10.com/app")
    field = page.locator('#dialog input[type=password]')
    expect(field).to_be_empty()
    assert page.locator("#dialog").evaluate("n => n.scrollWidth <= n.clientWidth")
    field.fill("synthetic-test-value")
    page.get_by_role("button", name="验证并保存").click()
    expect(page.locator("#dialog")).not_to_be_visible()
    expect(page.get_by_role("button", name="立即同步")).to_be_enabled()
    page.get_by_role("button", name="更换 Token").click()
    expect(field).to_be_empty()
    assert not errors, errors
    page.close()
    print(f"Onboarding passed: {width} x {height}")


def check(browser, url, width, height, output):
    page = browser.new_page(viewport={"width": width, "height": height})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.set_default_timeout(8000)
    page.goto(url)
    expect(page.locator(".quote")).to_have_count(2)
    if width <= 820:
        page.locator("#toggle").click()
    page.locator("#help").click()
    expect(page.locator("#detail")).to_contain_text("无需 Token")
    expect(page.locator('#dialog input[type=password]')).to_have_count(0)
    page.keyboard.press("Escape")
    if page.locator("#shade").is_visible():
        page.locator("#shade").click()
    expect(page.locator(".calculation")).to_contain_text("4.15")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    if output:
        page.screenshot(path=output / f"workbench-{width}.png")
    page.locator(".quote .ref").first.click()
    expect(page.locator("#detail")).to_contain_text("67.05")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="重新提问").click()
    expect(page.locator(".quote")).to_have_count(2)

    def navigate(name):
        if width <= 820:
            page.locator("#toggle").click()
        page.locator(f'[data-page="{name}"]').click()

    navigate("review")
    expect(page.locator(".movement")).to_have_count(3)
    expect(page.locator(".movement").last).to_contain_text("证据不足")
    expect(page.locator(".movement").first).to_contain_text("+0.50%")
    if output:
        page.screenshot(path=output / f"review-{width}.png")
    navigate("chat")
    expect(page.locator(".quote")).to_have_count(2)
    page.locator("#question").fill("美国11月CPI同比市场预期比前值差多少个基点？")
    page.keyboard.press("Enter")
    expect(page.locator(".calculation")).to_contain_text("20 个基点")
    expect(page.locator(".calculation small")).to_contain_text("市场预期 3.20% − 前值 3.00%")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.locator(".calculation .ref").click()
    expect(page.locator("#detail")).to_contain_text("预期3.20%，前值3.00%")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="贵金属行情").click()
    expect(page.locator(".partial")).to_have_count(1)
    expect(page.locator(".excerpt")).to_contain_text("钯金")
    navigate("evaluation")
    expect(page.locator(".case")).to_have_count(96)
    if output:
        page.screenshot(path=output / f"evaluation-{width}.png")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    expect(page.locator(".scores")).to_contain_text("96 / 96")
    page.get_by_role("searchbox").fill("F006")
    page.locator(".case").click()
    answer = page.locator("#detail pre").first
    expect(answer).to_contain_text("沪铜主力收盘价 74520 元/吨")
    expect(answer).to_contain_text("伦铜收盘价 9420 美元/吨")
    expect(page.locator("#detail pre + p").first).to_contain_text("检索 006、008")
    page.keyboard.press("Escape")
    page.get_by_role("searchbox").fill("")
    page.locator("#run").select_option("baseline")
    expect(page.locator(".scores")).to_contain_text("58 / 96")
    page.locator("#run").select_option("snapshot")
    expect(page.locator(".scores")).to_contain_text("91 / 96")
    page.locator("#outcome").select_option("improved")
    page.get_by_role("searchbox").fill("F024")
    expect(page.locator(".case")).to_have_count(1)
    page.locator(".case").click()
    expect(page.locator("#detail")).to_contain_text("69.43")
    expect(page.locator("#detail")).to_contain_text("74.22")
    page.keyboard.press("Escape")
    navigate("data")
    page.get_by_role("button", name="2026-11-29").click()
    page.locator("#question").fill("美油最低价是多少？")
    page.keyboard.press("Enter")
    expect(page.locator(".refused")).to_have_count(1)
    expect(page.locator("#result h1")).to_contain_text("2026-11-29")
    page.locator("#question").fill('<img src=x onerror="alert(1)">')
    page.locator("#send").click()
    expect(page.locator(".refused")).to_have_count(1)
    expect(page.locator("#result h1")).to_contain_text("<img")
    expect(page.locator("#result h1 img")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    assert not errors, errors
    page.close()
    print(f"Passed: {width} x {height}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--chromium")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chromium)
        for width, height in [(1440, 920), (390, 844), (1080, 775)]:
            check_onboarding(browser, args.url, width, height)
            check(browser, args.url, width, height, args.screenshots)
        browser.close()
