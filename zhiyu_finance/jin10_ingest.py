"""Synchronize licensed Jin10 MCP news into a local, source-linked RAG corpus.

    python -m zhiyu_finance.jin10_ingest probe                  # handshake + read one page per feed
    python -m zhiyu_finance.jin10_ingest sync                   # automatic history scan or incremental top-up
    python -m zhiyu_finance.jin10_ingest sync --days 7          # re-read the last 7 days, today included
    python -m zhiyu_finance.jin10_ingest sync --date 2026-11-29 # re-read exactly one day

The token comes from :mod:`zhiyu_finance.credentials` (environment, then DPAPI), so the GUI
and this tool always agree on which credential is in play.
"""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from html import unescape
from itertools import chain
import json
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from time import sleep
from threading import Event, Thread
from urllib.parse import urlsplit

import httpx

from .config import DEMO_DB, MARKET_TZ, SOURCE_DB as DEFAULT_DB
from .credentials import load_token
from . import sync_ledger
from .sync_checkpoint import Checkpoint


ENDPOINT = "https://mcp.jin10.com/mcp"
FEEDS = {"flash": "list_flash", "news": "list_news"}
DB_WRITE_TIMEOUT = 30
AUTH_MESSAGE = ("金十 Token 已失效或未授权，请在「同步 → 金十授权设置」中重新验证。"
                "如设置了 JIN10_MCP_TOKEN，也请更新该环境变量。")


class SyncError(Exception):
    pass


class Jin10AuthError(SyncError):
    pass


class Jin10ConnectError(SyncError):
    pass


class Jin10ProxyError(SyncError):
    pass


class Jin10RateLimitError(SyncError):
    pass


class Jin10ReadError(SyncError):
    pass


class Jin10ReadTimeout(Jin10ReadError):
    pass


SSE_REPLY_SECONDS = 90
SSE_DRAIN_SECONDS = 0.5
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


def _sse(response, request_id):
    """Allow normal EOF (and HTTP keep-alive), but bound idle and heartbeat streams."""
    ready, done, cancel = Event(), Event(), Event()
    result = []

    def read():
        data = []
        try:
            for line in chain(response.iter_lines(), ("",)):
                if cancel.is_set() or getattr(response, "num_bytes_downloaded", 0) > MAX_RESPONSE_BYTES:
                    break
                if result:
                    continue  # Consume the HTTP trailer to EOF for connection reuse.
                if line.startswith("data:"):
                    data.append(line[5:].lstrip(" "))
                elif not line and data:
                    message = json.loads("\n".join(data))
                    data.clear()
                    if isinstance(message, dict) and message.get("id") == request_id:
                        result.append(message)
                        ready.set()
        except (httpx.HTTPError, OSError, ValueError, RuntimeError):
            pass  # No transport details, response bodies or cursors in public errors.
        finally:
            done.set()
            ready.set()

    Thread(target=read, daemon=True, name="jin10-sse").start()
    if not ready.wait(SSE_REPLY_SECONDS):
        cancel.set()
        raise Jin10ReadTimeout("等待金十事件流响应超时。")
    if not result:
        raise Jin10ReadError("金十事件流中断或未返回对应响应。")
    if not done.wait(SSE_DRAIN_SECONDS):
        cancel.set()  # The caller's stream context closes an open response.
    return result[0]


class Jin10:
    def __init__(self, token: str, client: httpx.Client):
        self.client = client
        self.headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json, text/event-stream",
        }
        self.request_id = 0
        self.capabilities = {}

    def connect(self) -> None:
        result = self.request("initialize", {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "zhiyu-rag-jin10", "version": "1.0"},
        })
        version = result.get("protocolVersion")
        if version not in {"2025-11-25", "2025-06-18", "2025-03-26"}:
            raise SyncError("金十返回了当前客户端不支持的 MCP 协议版本。")
        self.headers["MCP-Protocol-Version"] = version
        self.capabilities = result.get("capabilities", {})
        self.request("notifications/initialized", {}, notification=True)

    def request(self, method: str, params: dict, *, notification: bool = False) -> dict:
        description = params.get("name", method) if method == "tools/call" else method
        for attempt in range(3):
            try:
                return self.send(method, params, notification=notification)
            except httpx.ProxyError:
                raise Jin10ProxyError("金十代理连接失败，请检查代理设置。") from None
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if attempt == 2:
                    raise Jin10ConnectError(f"{description} 连接失败（{type(exc).__name__}，已重试）。") from None
                sleep(2 ** attempt)
            except httpx.ReadTimeout:
                raise Jin10ReadTimeout(f"{description} 等待金十响应超时。") from None
            except (httpx.ReadError, httpx.RemoteProtocolError, httpx.WriteError):
                raise Jin10ReadError(f"{description} 连接中断。") from None
            except (httpx.WriteTimeout, httpx.PoolTimeout):
                raise SyncError(f"{description} 发送请求或等待连接超时，请稍后重试。") from None

    def send(self, method: str, params: dict, *, notification: bool = False) -> dict:
        self.request_id += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            payload["id"] = self.request_id
        with self.client.stream("POST", ENDPOINT, json=payload, headers=self.headers) as response:
            status = response.status_code
            if status in (401, 403):
                raise Jin10AuthError(AUTH_MESSAGE)
            if status == 429:
                raise Jin10RateLimitError("金十接口限流或额度不足，本次同步没有提交。")
            if status in (502, 503, 504):
                raise Jin10ReadError("金十服务暂时不可用，请稍后重试。")
            if not 200 <= status < 300:
                raise SyncError(f"{method} 返回 HTTP {status}。")
            session = response.headers.get("MCP-Session-Id")
            if session:
                self.headers["MCP-Session-Id"] = session
            content_type = response.headers.get("Content-Type", "").lower()
            if notification:
                # Empty notifications end immediately. Do not drain arbitrary
                # unbounded bodies from peers that respond with a stream.
                if response.headers.get("content-length") == "0" or status == 204:
                    response.read()
                return {}
            if "text/event-stream" in content_type:
                return self.result(method, _sse(response, self.request_id))
            if "application/json" not in content_type:
                raise SyncError(f"{method} 返回了非 MCP 内容。")
            try:
                message = json.loads(response.read())
            except ValueError:
                raise Jin10ReadError("金十返回的 JSON 不完整或无效。") from None
            return self.result(method, message)

    def result(self, method: str, message: dict) -> dict:
        if not isinstance(message, dict) or message.get("id") != self.request_id:
            raise SyncError(f"{method} 响应 ID 不匹配。")
        if "error" in message:
            error = message["error"]
            if isinstance(error, dict) and str(error.get("code")) == "429":
                raise Jin10RateLimitError("金十接口限流或额度不足。")
            if isinstance(error, dict) and str(error.get("code")) in ("401", "403"):
                raise Jin10AuthError(AUTH_MESSAGE)
            raise SyncError(f"{method} 返回 MCP 错误。")
        if not isinstance(message.get("result"), dict):
            raise SyncError(f"{method} 缺少 MCP result。")
        return message["result"]

    def tools(self) -> dict:
        schemas, params, seen = {}, {}, set()
        while True:
            result = self.request("tools/list", params)
            schemas.update({tool["name"]: tool.get("inputSchema", {}) for tool in result["tools"]})
            cursor = result.get("nextCursor")
            if not cursor:
                return schemas
            if cursor in seen:
                raise SyncError("金十工具列表的分页游标重复。")
            seen.add(cursor)
            params = {"cursor": cursor}

    def page(self, name: str, schema: dict, cursor: str | None = None) -> dict:
        args = {}
        properties = schema.get("properties", {})
        if cursor is not None:
            if "cursor" not in properties:
                raise SyncError(f"{name} 有下一页，但未声明 cursor 参数。")
            args["cursor"] = cursor
        if set(schema.get("required", [])) - args.keys():
            raise SyncError(f"{name} 的必填参数与当前接入方式不一致。")
        data = self.tool_data(name, args)
        if (not isinstance(data, dict) or not isinstance(data.get("items"), list)
                or not isinstance(data.get("has_more"), bool)):
            raise SyncError(f"{name} 返回的数据或分页字段不符合文档。")
        return data

    def tool_data(self, name: str, args: dict):
        result = self.request("tools/call", {"name": name, "arguments": args})
        body = result.get("structuredContent")
        if isinstance(body, dict) and str(body.get("status")) in ("401", "403"):
            raise Jin10AuthError(AUTH_MESSAGE)
        if isinstance(body, dict) and str(body.get("status")) == "429":
            raise Jin10RateLimitError("金十接口限流或额度不足。")
        if result.get("isError"):
            raise SyncError(f"{name} 调用失败，请核对权限和调用额度。")
        if not isinstance(body, dict):
            raise SyncError(f"{name} 缺少用于机器读取的 structuredContent。")
        if str(body.get("status")) != "200":
            raise SyncError(f"{name} 未返回成功的数据响应。")
        if "data" not in body:
            raise SyncError(f"{name} 的成功响应缺少 data。")
        return body["data"]


def clean_text(value: str | None) -> str:
    text = re.sub(r"<[^>]*>", " ", value or "")
    return " ".join(unescape(text).split())


def normalize(item: dict, feed: str) -> dict:
    if not isinstance(item, dict):
        raise SyncError(f"{feed} 条目并非对象。")
    if "time" not in item:
        raise SyncError(f"{feed} 条目缺少发布时间。")
    try:
        stamp = datetime.fromisoformat(item["time"])
        if stamp.utcoffset() is None:
            raise SyncError("接口返回了没有时区的新闻时间。")
        published = stamp.astimezone(MARKET_TZ)
    except (TypeError, ValueError, OverflowError):
        raise SyncError(f"{feed} 条目的发布时间无效，本次同步没有提交。") from None
    item_id = str(item.get("id") or "")
    url = item.get("url")
    if not url and re.fullmatch(r"[0-9]+", item_id):
        base = "https://flash.jin10.com/detail/" if feed == "flash" else "https://xnews.jin10.com/details/"
        url = base + item_id
    if not isinstance(url, str):
        raise SyncError(f"{feed} 条目缺少可用的原文链接。")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname
            or not (parsed.hostname == "jin10.com" or parsed.hostname.endswith(".jin10.com"))):
        raise SyncError("接口返回了非金十 HTTPS 原文链接。")
    if not item_id:
        tail = parsed.path.rstrip("/").rsplit("/", 1)[-1]
        item_id = tail if tail.isdigit() else sha256(url.encode("utf-8")).hexdigest()
    return {
        "id": f"jin10:{feed}:{item_id}",
        "feed": feed,
        "title": clean_text(item.get("title")),
        "text": clean_text(item.get("content") if feed == "flash" else item.get("introduction")),
        "published_at": published.isoformat(timespec="seconds"),
        "market_date": published.date().isoformat(),
        "source_url": url,
    }


MAX_PAGES = 500
OVERLAP = timedelta(minutes=5)


class PageLimitError(SyncError):
    pass


def market_now():
    return datetime.now(MARKET_TZ).replace(microsecond=0)


def collect(jin: Jin10, feed: str, schema: dict, first: date | datetime | None, last: date,
            max_pages: int, checkpoint=None, *, details=None) -> tuple[list[dict], int, str]:
    """Scan newest first. A tied timestamp is not a safe early stopping point."""
    name = FEEDS[feed]
    lower = datetime.combine(first, time.min, MARKET_TZ) if type(first) is date else first
    upper = datetime.combine(last + timedelta(days=1), time.min, MARKET_TZ)
    durable = isinstance(checkpoint, Checkpoint)
    saved = (checkpoint.load(feed) if durable else
             checkpoint.pop(feed, None) if checkpoint is not None else None)
    cutoff = min(market_now(), upper) if details is not None else upper
    found, seen, cursor, previous, start, cutoff, stop = saved or ({}, set(), None, None, 1, cutoff, None)
    resumed = bool(saved)
    count = start - 1
    while not stop:
        if count >= max_pages:
            if durable:
                checkpoint.discard(feed)
            raise PageLimitError(f"{name} 达到分页上限，未提交本轮，请缩小范围或调高 --max-pages。")
        try:
            page = jin.page(name, schema, cursor)
        except (Jin10ConnectError, Jin10ReadError, Jin10RateLimitError):
            if checkpoint is not None and not durable and cursor:
                checkpoint[feed] = found, seen, cursor, previous, count + 1, cutoff, None
            raise
        except SyncError as exc:
            # Only an unusable continuation gets one fresh start, never retry a 429 or auth error.
            if saved and cursor and type(exc) is SyncError:
                if durable:
                    checkpoint.discard(feed)
                return collect(jin, feed, schema, first, last, max_pages, checkpoint, details=details)
            raise
        saved = None
        count += 1
        batch = []
        for item in page["items"]:
            row = normalize(item, feed)
            stamp = datetime.fromisoformat(row["published_at"])
            if previous is not None and stamp > previous:
                raise SyncError(f"{name} 未按发布时间倒序返回，无法可靠确认日期覆盖。")
            previous = stamp
            if (lower is None or lower <= stamp) and stamp < upper and stamp <= cutoff:
                found[row["id"]] = row
                batch.append(row)
        cursor = None
        if not page["has_more"]:
            stop = "server_end"
        elif lower is not None and previous is not None and previous < lower:
            stop = "reached_earlier_date"
        else:
            cursor = page.get("next_cursor") or page.get("next_offset")
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise SyncError(f"{name} 缺少有效的下一页游标（next_offset / next_cursor）。")
            seen.add(cursor)
        if durable:
            checkpoint.save(feed, count, batch, previous.isoformat() if previous else None,
                            cursor, cutoff.isoformat(), stop)
    if details is not None:
        since = max(previous, lower) if previous and lower else previous
        if since is not None and since > cutoff:
            since = None
        limited = stop == "server_end" and (lower is None or since is None or since > lower)
        details.update(items=len(found), pages=count, stop=stop, limited=limited, resumed=resumed,
                       requested_from=lower.isoformat() if lower else None,
                       start=since.isoformat() if since else None, end=cutoff.isoformat())
    return list(found.values()), count, stop


def prepare_db(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS articles (
            id TEXT PRIMARY KEY, feed TEXT NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL,
            published_at TEXT NOT NULL, market_date TEXT NOT NULL, source_url TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS articles_by_date ON articles (market_date, published_at);
        CREATE TABLE IF NOT EXISTS sync_days (
            market_date TEXT PRIMARY KEY, recorded_at TEXT NOT NULL,
            flash_stop TEXT NOT NULL, news_stop TEXT NOT NULL
        );
    """)


def start_date(path: Path, last: date) -> date:
    if not path.is_file():
        return last
    with closing(sqlite3.connect(path)) as db, db:
        prepare_db(db)
        value = db.execute("SELECT max(market_date) FROM sync_days WHERE market_date < ?",
                           (last.isoformat(),)).fetchone()[0]
    if value:
        try:
            return date.fromisoformat(value) + timedelta(days=1)
        except ValueError:
            raise SyncError("本地同步记录的日期无效，请用 --date 或 --days 指定要重同步的日期。") from None
    return last


def resolve_range(today: date, days: int, explicit: date | None = None) -> tuple[date, date]:
    """Inclusive ``(first, last)`` window for one sync run.

    ``--date`` pins a single day. Otherwise the window ends today and spans
    ``days`` days, so ``--days 1`` means today and ``--days 7`` means today plus
    the six days before it. Automatic scans use per-feed timestamps instead.
    """
    if explicit is not None:
        return explicit, explicit
    if not 1 <= days <= today.toordinal():
        raise ValueError("同步天数超出有效日期范围。")
    return today - timedelta(days=days - 1), today


def earliest_covered(rows_by_feed: dict[str, list[dict]], stops: dict[str, str],
                     first: date, last: date) -> date | None:
    """Oldest day that every feed provably scanned, or None when none is provable.

    A feed that stopped with ``reached_earlier_date`` walked past the window, so
    it covers the whole thing. A feed that hit ``server_end`` only covers back to
    its oldest returned record — this legacy helper describes touched dates only,
    never full-day proof. New scans use sync_ledger instead.
    """
    if not rows_by_feed:
        return None
    start = first
    for feed, rows in rows_by_feed.items():
        if stops.get(feed) == "reached_earlier_date":
            feed_start = first
        elif rows:
            feed_start = min(date.fromisoformat(row["market_date"]) for row in rows)
        else:
            return None
        start = max(start, feed_start)
    return start if start <= last else None


def verify_token(token: str, *, direct: bool = True) -> str:
    """Handshake, list tools and read one page per feed; return a short report.

    Raises :class:`SyncError` with a reason the GUI can show as-is — none of the
    messages contain the token or a response body.
    """
    token = (token or "").strip()
    if not token:
        raise SyncError("没有填写 Token。")
    with httpx.Client(timeout=httpx.Timeout(90, connect=20), follow_redirects=False,
                      trust_env=not direct) as client:
        jin = Jin10(token, client)
        jin.connect()
        schemas = jin.tools()
        missing = set(FEEDS.values()) - schemas.keys()
        if missing:
            raise SyncError("当前账号缺少接口：" + ", ".join(sorted(missing)))
        counts = {}
        for feed, name in FEEDS.items():
            page = jin.page(name, schemas[name])
            for item in page["items"]:
                normalize(item, feed)
            counts[name] = len(page["items"])
    return "认证通过：" + "、".join(f"{name} 首批 {count} 条" for name, count in counts.items())


@contextmanager
def news_writer(path: Path, *, initialize: bool = False):
    """Serialize writes to the corpus and give lock contention a recoverable error."""
    try:
        with closing(sqlite3.connect(path, timeout=DB_WRITE_TIMEOUT)) as db, db:
            if initialize:
                prepare_db(db)
            db.execute("BEGIN IMMEDIATE")
            yield db
    except sqlite3.OperationalError as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise SyncError("本地新闻库正被另一个任务使用，请等它完成后重试。") from None
        raise


def store_articles(path: Path, rows: list[dict], first: date, last: date, stops: dict,
                   covered_from: date | None) -> int:
    """Legacy writer. Queryable dates here never certify intervals or advance automatic scans."""
    path.parent.mkdir(parents=True, exist_ok=True)
    start = covered_from
    marked = 0
    with news_writer(path, initialize=True) as db:
        if rows:
            db.executemany("""
                INSERT INTO articles (id, feed, title, text, published_at, market_date, source_url)
                VALUES (:id, :feed, :title, :text, :published_at, :market_date, :source_url)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title, text=excluded.text,
                  published_at=excluded.published_at, market_date=excluded.market_date,
                  source_url=excluded.source_url
            """, rows)
        if start is not None and start <= last:
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            days = ((start + timedelta(days=i)).isoformat() for i in range((last - start).days + 1))
            db.executemany("""
                INSERT OR REPLACE INTO sync_days (market_date, recorded_at, flash_stop, news_stop)
                VALUES (?, ?, ?, ?)
            """, ((day, now, stops["flash"], stops["news"]) for day in days))
            marked = (last - start).days + 1
        if rows or marked:
            # The index must see same-second edits and edits with no new coverage day.
            sync_ledger.revision(db)
    return marked


def load_documents(day: date, path: Path = DEFAULT_DB) -> list[dict]:
    """Read one synchronized day in chronological order for RAG indexing."""
    if not path.is_file():
        raise SyncError("尚无金十本地数据，请先执行同步。")
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sync_days WHERE market_date = ?",
                          (day.isoformat(),)).fetchone():
            raise SyncError("这个日期尚未完成同步。")
        return [dict(row) for row in db.execute(
            "SELECT * FROM articles WHERE market_date = ? ORDER BY published_at, id",
            (day.isoformat(),),
        )]


def archive_flash_text(path: Path, first: date | None = None, last: date | None = None) -> int:
    """Write one UTF-8 file per day from the complete stored flash records."""
    if not path.is_file():
        raise SyncError("尚无金十本地数据，请先执行同步。")
    directory = path.with_name("jin10_flash_text")
    directory.mkdir(exist_ok=True)
    # Serialize exports with sync writes so an older snapshot cannot replace a newer file.
    with news_writer(path) as db:
        days = db.execute("SELECT DISTINCT market_date FROM articles WHERE feed='flash' ORDER BY 1")
        written = 0
        for (key,) in days:
            day = date.fromisoformat(key)
            destination = directory / f"{day}.txt"
            in_window = (first is None or day >= first) and (last is None or day <= last)
            if not in_window and destination.is_file():
                continue
            entries = db.execute("""
                SELECT published_at, title, text FROM articles
                WHERE market_date=? AND feed='flash' ORDER BY published_at, id
            """, (key,))
            temp = None
            try:
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                        suffix=".tmp", delete=False) as stream:
                    temp = Path(stream.name)
                    stream.write(f"金十快讯 {day}（UTC+8）\n\n")
                    for stamp, title, body in entries:
                        stream.write(stamp + "\n")
                        if title and title != body:
                            stream.write(title + "\n")
                        if body:
                            stream.write(body + "\n")
                        stream.write("\n")
                temp.replace(destination)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
            written += 1
        return written


def needs_sync(db: Path) -> bool:
    """True when the corpus has nothing stored for yesterday or later."""
    if not db.is_file():
        return True
    with closing(sqlite3.connect(db)) as connection:
        try:
            row = connection.execute("SELECT max(market_date) FROM sync_days").fetchone()
        except sqlite3.Error:
            return True
    if not row or not row[0]:
        return True
    try:
        newest = date.fromisoformat(row[0])
    except ValueError:
        return True
    return newest < datetime.now(MARKET_TZ).date() - timedelta(days=1)


def sync(db: Path, *, days: int | None = None, day: date | None = None,
         max_pages: int = MAX_PAGES, direct: bool = True) -> dict:
    """No window means automatic backfill/incremental. Explicit windows never skip an auto gap."""
    if db.resolve() == DEMO_DB.resolve():
        raise SyncError("演示库不支持金十同步。")
    today = market_now().date()
    if type(max_pages) is not int or max_pages < 1:
        raise SyncError("每路分页上限必须是正整数。")
    if days is not None and day is not None:
        raise SyncError("不能同时指定日期和天数。")
    automatic = days is None and day is None
    first, last = None, today
    if not automatic:
        try:
            first, last = resolve_range(today, days, day)
        except (TypeError, ValueError, OverflowError):
            raise SyncError("同步天数超出有效日期范围。") from None
        if last > today:
            raise SyncError("不能同步未来日期。")
    token = load_token()
    if not token:
        raise SyncError("尚未配置金十 Token。请先通过授权设置或环境变量配置。")
    window = ["auto" if automatic else "manual", str(first), str(last)]
    with httpx.Client(timeout=httpx.Timeout(90, connect=20), follow_redirects=False,
                      trust_env=not direct) as client:
        jin = Jin10(token, client)
        jin.connect()
        schemas = jin.tools()
        missing = set(FEEDS.values()) - schemas.keys()
        if missing:
            raise SyncError("当前账号缺少接口：" + ", ".join(sorted(missing)))
        db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db, timeout=DB_WRITE_TIMEOUT)) as connection:
            prepare_db(connection)
            pending = Checkpoint(connection, db, token, window, max_pages)
            rows, feeds = [], {}
            try:
                for feed, name in FEEDS.items():
                    lower = first
                    if automatic and feed in pending.heads:
                        lower = datetime.fromisoformat(pending.heads[feed]) - OVERLAP
                        if lower > market_now():
                            raise SyncError("本机时钟早于已同步进度，请先核对时间。")
                    detail = feeds[feed] = {}
                    items, _, _ = collect(jin, feed, schemas[name], lower, last, max_pages,
                                          pending, details=detail)
                    rows.extend(items)
            except (Jin10ReadError, Jin10ConnectError, Jin10RateLimitError, Jin10ProxyError):
                pending.interrupted()
                raise
            except SyncError:
                with connection:
                    pending.finish()
                raise
            recorded = market_now()
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if automatic and pending.heads != dict(connection.execute(
                        "SELECT feed,scanned_to FROM jin10_heads WHERE account=?", (pending.account,))):
                    raise SyncError("另一个任务已更新同步进度，请重试。")
                changed = sync_ledger.publish(connection, pending.account, feeds, rows, automatic,
                                              recorded.isoformat())
                pending.finish()
                totals = connection.execute("SELECT count(*) FROM articles").fetchone()[0]

    start = [r["start"] for r in feeds.values() if r["start"]]
    since = max(start) if len(start) == len(FEEDS) else None
    until = min(r["end"] for r in feeds.values())
    shared = list(sync_ledger.slices(since, until)) if since and since < until else []
    full = [d for d, part in shared if part == ("00:00:00", "24:00:00")]
    first_date = first or (date.fromisoformat(min(start)[:10]) if start else last)
    try:
        archived = archive_flash_text(db, first_date, last)
    except (OSError, sqlite3.Error, SyncError):
        archived = None  # The authoritative DB transaction already succeeded.
    return dict({"from": first_date.isoformat(), "to": last.isoformat()},
                mode=("incremental" if pending.heads else "backfill") if automatic else "manual",
                covered_from=full[0] if full else None, days_marked=len(full),
                joint_start=since if shared else None, joint_end=until if shared else None,
                limited=any(r["limited"] for r in feeds.values()),
                articles=len(rows), total_articles=totals, cumulative_full_in_window=changed,
                feeds=feeds, flash_text_files=archived, up_to_date=False)


def format_report(report: dict, note: str = "") -> str:
    """Turn a :func:`sync` report into the sentences the GUI shows.

    The point is honesty about coverage: a 7-day request that the server only
    answers back to three days must say so, instead of implying seven.
    """
    if report.get("up_to_date"):
        return "本地已经是最新，没有需要补的日期。"
    feeds = report.get("feeds", {})
    flash = feeds.get("flash", {}).get("items", 0)
    news = feeds.get("news", {}).get("items", 0)
    lines = [f"同步完成（请求 {report['from']} 至 {report['to']}）。",
             f"取回快讯 {flash} 条、资讯 {news} 条。"]
    covered = report.get("covered_from")
    marked = report.get("days_marked", 0)
    if "joint_start" in report:
        lines[0] = f"本轮同步结束，本地累计 {report['total_articles']} 条。"
        lines[1] = "本轮取回" + "、".join(
            f"{name} {feeds[key]['items']} 条（{feeds[key]['pages']} 页"
            + ("，末页" if feeds[key]["stop"] == "server_end" else "")
            + ("，已续传" if feeds[key]["resumed"] else "") + "）"
            for key, name in (("flash", "快讯"), ("news", "资讯"))
        ) + "。"
        lines.append(f"本轮双路完整覆盖 {marked} 个自然日。")
        if report["joint_end"] and report["joint_end"][11:19] != "00:00:00":
            lines.append(f"{report['joint_end'][:10]} 仅覆盖至 {report['joint_end'][11:19]}（UTC+8）。")
        if report["joint_start"]:
            lines.append(f"双路扫描区间（UTC+8）{report['joint_start'][:19]} 至 {report['joint_end'][:19]}。")
        else:
            lines.append("本轮没有可确认的双路共同区间。")
        if report["limited"]:
            lines.append("已到服务端末页，仅部分覆盖。更早的历史范围未获确认。")
        if report["flash_text_files"] is None:
            lines.append("数据库已保存，文本归档失败，可用 archive-text 重建。")
    elif covered and marked:
        lines.append(f"实际覆盖 {covered} 至 {report['to']}，共 {marked} 天标记为已完成。")
        if covered > report["from"]:
            lines.append(f"服务端只回溯到 {covered}，更早的日期未计入已同步，下次会再试。")
    elif not marked:
        lines.append("这次没有可确认的日期，未把任何一天标记为已同步。")
    if note:
        lines.append(note)
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["probe", "sync", "export", "archive-text"])
    parser.add_argument("--date", type=date.fromisoformat, help="UTC+8 date, YYYY-MM-DD")
    parser.add_argument("--days", type=int,
                        help="同步最近 N 天（含今天），例如 --days 7；与 --date 互斥")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES)
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--direct", action="store_true", default=True, help="直连（默认）")
    network.add_argument("--proxy", dest="direct", action="store_false", help="使用系统代理")
    args = parser.parse_args()
    today = datetime.now(MARKET_TZ).date()
    if args.date is not None and args.days is not None:
        parser.error("--date 与 --days 不能同时使用。")
    if args.days is not None and args.days < 1:
        parser.error("--days 必须大于 0。")
    day = today if args.days is not None else (args.date or today - timedelta(days=1))
    if args.max_pages < 1 or day > today:
        parser.error("不能指定未来日期，且 --max-pages 必须大于 0。")
    try:
        if args.action == "archive-text":
            print(f"已写入 {archive_flash_text(args.db, args.date, args.date)} 份金十快讯文本。")
            return 0
        if args.action == "export":
            for doc in load_documents(day, args.db):
                print(json.dumps(doc, ensure_ascii=False))
            return 0
        if args.action == "probe":
            token = load_token()
            if not token:
                raise SyncError("尚未配置金十 Token。请在界面「同步 → 金十授权设置」中填写，"
                                "或设置环境变量 JIN10_MCP_TOKEN。")
            with httpx.Client(timeout=httpx.Timeout(90, connect=20), follow_redirects=False,
                              trust_env=not args.direct) as client:
                jin = Jin10(token, client)
                jin.connect()
                schemas = jin.tools()
                missing = set(FEEDS.values()) - schemas.keys()
                if missing:
                    raise SyncError("当前账号缺少接口：" + ", ".join(sorted(missing)))
                if "resources" in jin.capabilities:
                    result = jin.request("resources/list", {})
                    print(f"resources/list 可读，首批 {len(result.get('resources', []))} 项。")
                for feed, name in FEEDS.items():
                    page = jin.page(name, schemas[name])
                    for item in page["items"]:
                        normalize(item, feed)
                    print(f"{name} 可读，首批 {len(page['items'])} 条。")
            return 0
        print(json.dumps(sync(args.db, days=args.days, day=args.date,
                              max_pages=args.max_pages, direct=args.direct),
                         ensure_ascii=False))
        return 0
    except SyncError as exc:
        print(str(exc), file=sys.stderr)
    except (httpx.HTTPError, OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        print(f"金十同步失败（{type(exc).__name__}），详情未打印，以免意外记录凭证或响应内容。",
              file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
