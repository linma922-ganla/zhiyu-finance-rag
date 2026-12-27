"""Real Chromium/HTTP exercise. All ratings are scripted fixtures, never human gold."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tests.annotation_smoke import running
from zhiyu_finance.meta.judge_v2 import compare
from zhiyu_finance.meta.panel import Panel
from zhiyu_finance.web import create_app
from zhiyu_finance.web_annotation import exercises, standalone


def pick(page, group, value):
    page.locator(f'#{group} button[data-value="{value}"]').click()


def fill(page, ability, score, reason, error=None):
    pick(page, "ability", ability)
    pick(page, "grades", score)
    if error:
        pick(page, "errors", error)
    page.fill("#reason", reason)
    page.click("#save")
    expect(page.locator("#saved")).to_have_text("已保存")


def submit(page):
    page.click("#submit")
    page.click("#confirm")
    expect(page.locator("#receipt")).to_be_visible()


def run(browser, folder, output):
    errors = []

    def visit(url, width=1360):
        page = browser.new_page(viewport={"width": width, "height": 920})
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_default_timeout(6000)
        page.goto(url)
        return page

    def capture(page, name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if output:
            page.screenshot(path=output / (name + ".png"), full_page=True)

    db = folder / "practice.db"
    with running(create_app("demo", annotation_db=db)) as base:
        page = visit(base + "/annotate")
        page.click("#scored")
        expect(page.locator("#title")).to_have_text("五级评分练习")
        page.click("#guide")
        expect(page.locator("#anchors li")).to_have_count(5)
        page.keyboard.press("Escape")
        fill(page, "NONE", 3, "没有实际回购金额", "M07")
        expect(page.locator("#issue")).to_contain_text("最高 2 分")
        pick(page, "grades", 2)
        page.click("#save")
        expect(page.locator("#count")).to_have_text("已完成 1 / 4")
        capture(page, "practice")
        page.reload()
        expect(page.locator("#count")).to_have_text("已完成 1 / 4")
        page.click("#prev")
        expect(page.locator("#reason")).to_have_value("没有实际回购金额")
        page.context.close()
        print("PASS V1 entry, V2 practice, grade veto, autosave and reload")

    db, tasks = folder / "panel.db", exercises()[:2]
    panel = Panel(db, tasks)
    tokens = panel.issue()
    with running(standalone(db, tasks, split="dev")) as base:
        a, b, reviewer = [visit(base + "/annotate#invite=" + tokens[role], width)
                          for role, width in (("a", 1360), ("b", 390), ("reviewer", 1440))]
        expect(reviewer.locator("#waiting")).to_contain_text("0 / 2")
        expect(a.locator("#ask")).to_contain_text("云岑")
        expect(b.locator("#ask")).to_contain_text("远汀")
        assert all("#invite" not in p.url for p in (a, b, reviewer))
        a.route("**/api/panel/save", lambda route: route.abort(), times=1)
        pick(a, "ability", "NONE")
        expect(a.locator("#alert")).to_be_visible()
        a.click("#retry")
        expect(a.locator("#saved")).to_have_text("已保存")
        fill(a, "NONE", 2, "甲：拟回购不能证明实际金额", "M07")
        a.click("#next")
        fill(a, "FULL", 5, "换算一致")
        a.click("#expert summary")
        a.get_by_label("事实准确性").select_option("5")
        a.click("#add")
        a.get_by_placeholder("从回答中摘录原文").fill("0.85 亿元")
        a.get_by_placeholder("从材料中摘录原文").fill("伪造原文")
        expect(a.locator("#issue")).to_contain_text("引文")
        expect(a.locator("#submit")).to_be_disabled()
        a.get_by_placeholder("从材料中摘录原文").fill("8,500 万元")
        expect(a.locator("#submit")).to_be_enabled()
        capture(a, "dimensions")
        submit(a)
        reviewer.reload()
        expect(reviewer.locator("#waiting")).to_contain_text("1 / 2")
        expect(reviewer.locator("#work")).to_be_hidden()
        assert "甲：" not in reviewer.inner_text("body")
        expect(b.locator("#count")).to_have_text("已完成 0 / 2")
        expect(b.locator("#quality")).to_be_hidden()
        fill(b, "FULL", 5, "乙：金额折算正确")
        capture(b, "mobile")
        b.click("#next")
        fill(b, "FULL", 4, "模拟偏宽打分")
        submit(b)
        reviewer.click("#refresh")
        expect(reviewer.locator("#peers")).to_contain_text("甲：")
        expect(reviewer.locator("#peers")).to_contain_text("模拟偏宽")
        reviewer.click("#more summary")
        expect(reviewer.locator("#detail")).to_contain_text("乙减甲均差 1.000")
        expect(reviewer.locator("#detail")).to_contain_text("可选分项未对齐 1 题")
        expect(reviewer.locator("nav button.flag")).to_have_count(1)
        capture(reviewer, "arbitration")
        fill(reviewer, "AMBIGUOUS", "skip", "待复核披露时间")
        reviewer.click("#next")
        fill(reviewer, "FULL", 5, "单位换算正确")
        submit(reviewer)
        expect(reviewer.locator("#freeze")).to_be_hidden()
        reviewer.reload()
        expect(reviewer.locator("#ask")).to_contain_text("云岑")
        fill(reviewer, "NONE", 2, "仅有上限，没有实际结果", "M07")
        submit(reviewer)
        reviewer.click("#freeze")
        reviewer.click("#cancel")
        reviewer.click("#freeze")
        reviewer.click("#confirm")
        expect(reviewer.locator("#receipt-title")).to_have_text("已冻结")
        expect(reviewer.locator("#freeze")).to_be_hidden()
        expect(reviewer.locator("#reason")).not_to_be_editable()
        capture(reviewer, "frozen")
        for p in (a, b, reviewer):
            p.context.close()
        print("PASS separate identities, reverse order, retry, quotes, sealed returns, unresolved and freeze")
    with running(standalone(db, tasks, split="dev")) as base:
        reviewer = visit(base + "/annotate#invite=" + tokens["reviewer"])
        expect(reviewer.locator("#receipt-title")).to_have_text("已冻结")
        reviewer.context.close()
    snapshot = Panel(db, tasks).snapshot()
    inputs, gold, predictions = (folder / f for f in ("inputs.jsonl", "frozen.json", "mock.jsonl"))
    inputs.write_text("".join(t.model_dump_json() + "\n" for t in tasks), encoding="utf8")
    gold.write_text(json.dumps(snapshot), encoding="utf8")
    with predictions.open("x", encoding="utf8") as stream:
        for t in tasks:
            stream.write(json.dumps(dict(case_id=t.case_id, model_id="scripted-smoke", simulated=True,
                input_hash=snapshot["input_hashes"][t.case_id], rubric_version="2.0",
                evaluation=snapshot["reviews"][1][t.case_id])) + "\n")
    report = compare(inputs, gold, predictions)
    assert report["simulated"] and report["summary"]["bias"] == 1.0
    assert report["summary"]["mae"] == 1.0 and report["summary"]["far"] == 1
    assert not errors, errors
    if output:
        (output / "simulated-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print("PASS restart, frozen snapshot, simulated V2 evaluation, bias right minus left +1")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--chromium")
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.chromium or (str(chrome) if chrome.exists() else None))
        try:
            run(browser, Path(tmp), args.screenshots)
        finally:
            browser.close()
