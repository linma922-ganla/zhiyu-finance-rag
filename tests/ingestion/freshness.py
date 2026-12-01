"""Measure index coverage and, optionally, one authorized sync into a temporary index."""

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter

from demo.build_demo_db import build
from tests.answers.evaluate_holdout import LOCAL
from tests.performance.response_time import percentiles
from zhiyu_finance.config import INDEX_DB, MARKET_TZ, SOURCE_DB
from zhiyu_finance.finance_rag import FinanceRag
from zhiyu_finance.jin10_ingest import SyncError, sync


def read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def indexed_articles(index):
    with closing(read_only(index)) as db:
        return {(day, key) for day, key in db.execute("""
            SELECT DISTINCT c.market_date, c.source_id
            FROM news_chunks c JOIN event_details e USING (source_id, part)
        """)}


def coverage(source, index, days, targets):
    indexed = indexed_articles(index)
    with closing(read_only(source)) as db:
        marked = {row[0] for row in db.execute("SELECT market_date FROM sync_days")}
        eligible = {(day, key) for day, key in db.execute("""
            SELECT market_date, id FROM articles WHERE trim(title) <> '' OR trim(text) <> ''
        """)}
    present = {entry for entry in indexed & eligible if entry[0] in marked}
    per_day = []
    for day in days:
        expected = {entry for entry in eligible if entry[0] == day}
        per_day.append(dict(day=day, sync_marked=day in marked, stored=len(expected),
                            searchable=len(expected & present)))
    per_target = [dict(day=day, target=label, covered=any((day, key) in present for key in keys))
                  for day, label, keys in targets]
    return dict(requested_dates=len(days), marked_dates=sum(d["sync_marked"] for d in per_day),
                searchable_dates=sum(d["searchable"] > 0 for d in per_day), days=per_day,
                expected_targets=len(per_target), covered_targets=sum(t["covered"] for t in per_target),
                targets=per_target)


def publish_lag(stamps, observed_at):
    ages = [(observed_at - datetime.fromisoformat(stamp)).total_seconds() for stamp in stamps]
    valid = [age for age in ages if age >= 0]
    return dict(sampled=len(ages), valid=len(valid), future_timestamps=len(ages) - len(valid),
                seconds=percentiles(valid))


def live_sample(folder):
    source, index = folder / "live.db", folder / "live_index.db"
    day = datetime.now(MARKET_TZ).date()
    start = perf_counter()
    report = sync(source, day=day)
    synced = perf_counter()
    if not report["days_marked"] or not report["articles"]:
        return dict(status="skipped", reason="no searchable date from sync", sync=report)
    rag = FinanceRag(source, index)
    rag.refresh()
    rows = {(row["source_id"], row["published_at"], row["feed"]) for row in rag.scoped_chunks(rag.days)}
    observed = datetime.now(MARKET_TZ)
    total = perf_counter() - start
    return dict(status="measured" if rows else "no_searchable_articles", sync=report,
                observed_at=observed.isoformat(timespec="seconds"), sync_seconds=round(synced - start, 4),
                index_and_read_seconds=round(total - (synced - start), 4),
                published_to_searchable=publish_lag([stamp for _, stamp, _ in rows], observed),
                feeds={feed: publish_lag([stamp for _, stamp, kind in rows if kind == feed], observed)
                       for feed in ("flash", "news")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="只读检查当前本地金十库")
    parser.add_argument("--live", action="store_true", help="使用本机授权，将今日快讯同步到临时库")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        source, index = folder / "demo.db", folder / "demo_index.db"
        anchor = date(2026, 11, 30)
        build(anchor, source)
        FinanceRag(source, index, demo=True).refresh()
        days = [(anchor + timedelta(days=i)).isoformat() for i in (-4, -3, -2, -1)]
        demo_targets = [(days[-1], label, (f"demo:flash:{key:03d}",) if key else ())
                        for label, key in [("黄金", 7), ("白银", 8), ("铂金", 9), ("钯金", 0)]]
        result = {"synthetic": coverage(source, index, days, demo_targets)}
        if args.local:
            days = [f"2026-11-{d}" for d in (28, 29, 30)] + ["2026-12-01"]
            result["local_snapshot"] = coverage(SOURCE_DB, INDEX_DB, days,
                                                [(f.day, f.subject, f.sources) for f in LOCAL])
        if args.live:
            try:
                result["live_sample"] = live_sample(folder)
            except SyncError as exc:
                # Preserve the failure type without exporting remote error text into the report.
                result["live_sample"] = dict(status="failed", error=type(exc).__name__)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(args.live and result["live_sample"]["status"] != "measured")


if __name__ == "__main__":
    raise SystemExit(main())
