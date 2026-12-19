"""Build a synthetic news corpus so the demo runs without a Jin10 token.

The output is a SQLite file with the same two tables the sync tool writes
(``articles`` and ``sync_days``), so the whole indexing pipeline runs unmodified.

    python demo/build_demo_db.py                # 以今天为锚点
    python demo/build_demo_db.py --anchor 2026-11-30
    python demo/build_demo_db.py --out /tmp/demo.sqlite3

Dates are relative to the anchor so that phrases such as 昨日 keep working
whenever the demo is rebuilt. Everything in ``fixtures/demo_corpus.json`` is
written by hand; no licensed feed content is copied here.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zhiyu_finance.config import DEMO_DB, MARKET_TZ  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "demo_corpus.json"

SCHEMA = """
CREATE TABLE articles (
    id TEXT PRIMARY KEY, feed TEXT NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL,
    published_at TEXT NOT NULL, market_date TEXT NOT NULL, source_url TEXT NOT NULL
);
CREATE INDEX articles_by_date ON articles (market_date, published_at);
CREATE TABLE sync_days (
    market_date TEXT PRIMARY KEY, recorded_at TEXT NOT NULL,
    flash_stop TEXT NOT NULL, news_stop TEXT NOT NULL
);
"""


def load_items(path: Path = FIXTURES) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload["items"] if isinstance(payload, dict) else payload
    if not items:
        raise SystemExit(f"{path} 里没有任何语料条目。")
    return sorted(items, key=lambda item: (item["offset"], item["time"]))


def build(anchor: date, out: Path, fixtures: Path = FIXTURES) -> dict:
    """Write a fresh demo database; existing file is replaced, never appended."""
    items = load_items(fixtures)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)

    rows = []
    for index, item in enumerate(items, start=1):
        day = anchor + timedelta(days=item["offset"])
        stamp = datetime.combine(day, time.fromisoformat(item["time"]), MARKET_TZ)
        rows.append({
            "id": f"demo:{item['feed']}:{index:03d}",
            "feed": item["feed"],
            "title": item["title"],
            "text": item["text"],
            "published_at": stamp.isoformat(timespec="seconds"),
            "market_date": day.isoformat(),
            "source_url": f"https://example.invalid/demo/{index:03d}",
        })

    recorded_at = datetime.combine(anchor, time(9, 0), MARKET_TZ).isoformat(timespec="seconds")
    days = sorted({row["market_date"] for row in rows})

    with closing(sqlite3.connect(out)) as db, db:
        db.executescript(SCHEMA)
        db.executemany(
            "INSERT INTO articles (id, feed, title, text, published_at, market_date, source_url)"
            " VALUES (:id, :feed, :title, :text, :published_at, :market_date, :source_url)",
            rows,
        )
        db.executemany(
            "INSERT INTO sync_days (market_date, recorded_at, flash_stop, news_stop)"
            " VALUES (?, ?, ?, ?)",
            [(day, recorded_at, "reached_earlier_date", "reached_earlier_date") for day in days],
        )
    return {"articles": len(rows), "days": days, "out": out}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成合成演示新闻库")
    parser.add_argument("--anchor", type=date.fromisoformat, default=date.today(),
                        help="最新一条新闻的日期，默认今天（UTC+8）")
    parser.add_argument("--out", type=Path, default=DEMO_DB)
    parser.add_argument("--fixtures", type=Path, default=FIXTURES)
    args = parser.parse_args(argv)

    stats = build(args.anchor, args.out, args.fixtures)
    print(f"已生成 {stats['out']}：{stats['articles']} 条合成新闻，"
          f"覆盖 {len(stats['days'])} 个同步日（{stats['days'][0]} 至 {stats['days'][-1]}，UTC+8）。")
    print("提示：语料为自编内容，数值与事件均属虚构。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
