"""SQLite evidence for the local Jin10 corpus. Intervals are half-open UTC+8 seconds.

An article, a covered interval and a completed automatic scan are different facts.
Never infer one from the presence or absence of another.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta
import sqlite3

from .config import MARKET_TZ

FEEDS = ("flash", "news")
DAY = timedelta(days=1)


def prepare(db):
    # No executescript: callers may already hold a write transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS jin10_identity (
        id INTEGER PRIMARY KEY CHECK(id=1), salt BLOB NOT NULL)""")
    db.execute("INSERT OR IGNORE INTO jin10_identity VALUES(1, randomblob(32))")
    db.execute("""CREATE TABLE IF NOT EXISTS jin10_heads (
        account TEXT, feed TEXT, scanned_to TEXT NOT NULL, PRIMARY KEY(account, feed))""")
    db.execute("""CREATE TABLE IF NOT EXISTS jin10_spans (
        account TEXT, feed TEXT, lo TEXT, hi TEXT NOT NULL,
        PRIMARY KEY(account,feed,lo), CHECK(lo < hi))""")
    db.execute("""CREATE TABLE IF NOT EXISTS jin10_pending (
        scope TEXT, feed TEXT, page INTEGER, touched REAL NOT NULL, payload BLOB NOT NULL,
        PRIMARY KEY(scope,feed,page))""")


def revision(db):
    db.execute("""CREATE TABLE IF NOT EXISTS corpus_revision (
        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL)""")
    db.execute("""INSERT INTO corpus_revision VALUES (1,1)
                  ON CONFLICT(id) DO UPDATE SET revision=revision+1""")


def union(pairs):
    merged = []
    for lo, hi in sorted(pairs):
        if lo >= hi:
            continue
        if merged and lo <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(hi, merged[-1][1])
        else:
            merged.append((lo, hi))
    return merged


def intersection(left, right):
    i = j = 0
    while i < len(left) and j < len(right):
        a, b = left[i]
        c, d = right[j]
        if max(a, c) < min(b, d):
            yield max(a, c), min(b, d)
        if b <= d:
            i += 1
        else:
            j += 1


def remember(db, account, feed, lo, hi, automatic):
    """Coalesce touching spans only. A later head must never fill a retention gap."""
    if not lo or hi <= lo:
        return
    args = (account, feed, hi, lo)
    where = "account=? AND feed=? AND lo<=? AND hi>=?"
    old = db.execute("SELECT min(lo),max(hi) FROM jin10_spans WHERE " + where, args).fetchone()
    if old[0]:
        db.execute("DELETE FROM jin10_spans WHERE " + where, args)
    db.execute("INSERT INTO jin10_spans VALUES(?,?,?,?)",
               (account, feed, min(lo, old[0] or lo), max(hi, old[1] or hi)))
    if automatic:
        db.execute("""INSERT INTO jin10_heads VALUES(?,?,?)
                      ON CONFLICT(account,feed) DO UPDATE SET scanned_to=max(scanned_to,excluded.scanned_to)""",
                   (account, feed, hi))


def slices(lo, hi):
    """Split at local midnights, including quiet days but never an empty last day."""
    current = date.fromisoformat(lo[:10])
    while lo < hi:
        key = current.isoformat()
        tomorrow = (current + DAY).isoformat() + "T00:00:00+08:00"
        yield key, (lo[11:19], "24:00:00" if hi >= tomorrow else hi[11:19])
        lo, current = tomorrow, current + DAY


def evidence(db):
    per_day = defaultdict(lambda: defaultdict(list))
    per_account = defaultdict(lambda: defaultdict(list))
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jin10_spans'").fetchone():
        for account, feed, lo, hi in db.execute("SELECT account,feed,lo,hi FROM jin10_spans ORDER BY lo"):
            per_account[account][feed].append((lo, hi))
    for feeds in per_account.values():
        for feed in FEEDS:
            for lo, hi in feeds[feed]:
                for key, part in slices(lo, hi):
                    per_day[key][feed].append(part)
        # Do not pair one account's flash with another's news.
        for lo, hi in intersection(feeds["flash"], feeds["news"]):
            for key, part in slices(lo, hi):
                per_day[key]["both"].append(part)
    return {key: {feed: union(spans) for feed, spans in row.items()} for key, row in per_day.items()}


def full(parts):
    return parts == [("00:00:00", "24:00:00")]


def describe(db: sqlite3.Connection, now=None, *, recent=7):
    """Read-only, including on pre-ledger databases. No account or checkpoint identifiers."""
    now = (now or datetime.now(MARKET_TZ)).astimezone(MARKET_TZ)
    today = now.date()
    proof = evidence(db)
    counts = {key: (n, imported, api) for key, n, imported, api in db.execute("""
        SELECT market_date, count(*), sum(id LIKE 'local:%'), sum(id LIKE 'jin10:%')
        FROM articles GROUP BY market_date""")}
    keys = set(proof) | counts.keys() | {r[0] for r in db.execute("SELECT market_date FROM sync_days")}
    keys.update((today - DAY * i).isoformat() for i in range(recent))
    # Old missing dates are implicit between spans. The workbench can request any week.
    days = {}
    for day in sorted(keys):
        n, imported, api = counts.get(day, (0, 0, 0))
        spans = proof.get(day, {})
        both = spans.get("both", [])
        status = ("complete" if full(both) and day < today.isoformat() else
                  "partial" if spans or n else "missing")
        days[day] = dict(status=status, articles=n, imported=imported, api=api,
                         through=both[-1][1] if both else None, intervals=both,
                         **{feed: spans.get(feed, []) for feed in FEEDS})
    return dict(today=today.isoformat(), days=days, complete=sum(d["status"] == "complete" for d in days.values()),
                partial=sum(d["status"] == "partial" for d in days.values()),
                articles=sum(n for n, _, _ in counts.values()), imported=sum(n for _, n, _ in counts.values()),
                api=sum(n for _, _, n in counts.values()))


def publish(db, account, reports, rows, automatic, recorded):
    """Publish both feeds together. sync_days remains a query index, not a watermark."""
    keys = {r["market_date"] for r in rows}
    for feed, r in reports.items():
        lo, hi = r["start"], r["end"]
        remember(db, account, feed, lo, hi, automatic)
        if lo:
            keys.update(k for k, _ in slices(lo, hi))
    # If a local copy was imported first, prefer its identical official counterpart.
    db.executemany("""DELETE FROM articles WHERE market_date=:market_date AND published_at=:published_at
                      AND feed=:feed AND title=:title AND text=:text AND id LIKE 'local:%'""", rows)
    db.executemany("""INSERT INTO articles(id,feed,title,text,published_at,market_date,source_url)
                   VALUES(:id,:feed,:title,:text,:published_at,:market_date,:source_url)
                   ON CONFLICT(id) DO UPDATE SET title=excluded.title,text=excluded.text,
                    published_at=excluded.published_at,market_date=excluded.market_date,
                    source_url=excluded.source_url""", rows)
    proof = evidence(db)
    complete = 0
    for day in sorted(keys):
        both = proof.get(day, {}).get("both", [])
        done = full(both) and day < recorded[:10]
        complete += int(done)
        tag = "interval_complete" if done else "interval_partial"
        db.execute("INSERT OR REPLACE INTO sync_days VALUES(?,?,?,?)", (day, recorded, tag, tag))
    if keys:
        revision(db)
    return complete
