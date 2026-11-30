"""Synchronize licensed Jin10 MCP news into a local, source-linked RAG corpus."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from html import unescape
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import urlsplit

import httpx

from config import MARKET_TZ, SOURCE_DB as DEFAULT_DB


ENDPOINT = "https://mcp.jin10.com/mcp"
FEEDS = {"flash": "list_flash", "news": "list_news"}


class SyncError(Exception):
    pass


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
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if attempt == 2:
                    raise SyncError(f"{description} 连接失败（{type(exc).__name__}，已重试）。") from None
                sleep(attempt + 1)
            except httpx.ReadTimeout:
                raise SyncError(f"{description} 等待金十响应超时。") from None

    def send(self, method: str, params: dict, *, notification: bool = False) -> dict:
        self.request_id += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            payload["id"] = self.request_id
        with self.client.stream("POST", ENDPOINT, json=payload, headers=self.headers) as response:
            status = response.status_code
            if status in (401, 403):
                raise SyncError(f"{method} 返回 HTTP {status}，请核对 Token 与接口权限。")
            if status == 429:
                raise SyncError("金十接口限流或额度不足，本次同步没有提交。")
            if not 200 <= status < 300:
                raise SyncError(f"{method} 返回 HTTP {status}。")
            session = response.headers.get("MCP-Session-Id")
            if session:
                self.headers["MCP-Session-Id"] = session
            if notification:
                return {}
            content_type = response.headers.get("Content-Type", "")
            if "text/event-stream" in content_type:
                data = []
                for line in response.iter_lines():
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip(" "))
                    elif not line and data:
                        message = json.loads("\n".join(data))
                        data.clear()
                        if isinstance(message, dict) and message.get("id") == self.request_id:
                            return self.result(method, message)
                raise SyncError(f"{method} 的事件流未返回对应响应。")
            if "application/json" not in content_type:
                raise SyncError(f"{method} 返回了非 MCP 内容。")
            return self.result(method, json.loads(response.read()))

    def result(self, method: str, message: dict) -> dict:
        if not isinstance(message, dict) or message.get("id") != self.request_id:
            raise SyncError(f"{method} 响应 ID 不匹配。")
        if "error" in message:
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
        result = self.request("tools/call", {"name": name, "arguments": args})
        if result.get("isError"):
            raise SyncError(f"{name} 调用失败，请核对权限和调用额度。")
        body = result.get("structuredContent")
        if not isinstance(body, dict):
            raise SyncError(f"{name} 缺少用于机器读取的 structuredContent。")
        if not isinstance(body, dict) or str(body.get("status")) != "200":
            raise SyncError(f"{name} 未返回成功的数据响应。")
        data = body["data"]
        if (not isinstance(data, dict) or not isinstance(data.get("items"), list)
                or not isinstance(data.get("has_more"), bool)):
            raise SyncError(f"{name} 返回的数据或分页字段不符合文档。")
        return data


def clean_text(value: str | None) -> str:
    text = re.sub(r"<[^>]*>", " ", value or "")
    return " ".join(unescape(text).split())


def normalize(item: dict, feed: str) -> dict:
    if not isinstance(item, dict):
        raise SyncError(f"{feed} 条目并非对象。")
    missing = {"time"} - item.keys()
    if missing:
        raise SyncError(
            f"{feed} 条目缺少 {', '.join(sorted(missing))}，返回字段为 {', '.join(sorted(item))}。"
        )
    stamp = datetime.fromisoformat(item["time"])
    if stamp.tzinfo is None:
        raise SyncError("接口返回了没有时区的新闻时间。")
    published = stamp.astimezone(MARKET_TZ)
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


def collect(jin: Jin10, feed: str, schema: dict, first: date, last: date, max_pages: int) -> tuple[list[dict], int, str]:
    name = FEEDS[feed]
    lower = datetime.combine(first, time.min, MARKET_TZ)
    upper = datetime.combine(last + timedelta(days=1), time.min, MARKET_TZ)
    found, seen = {}, set()
    cursor, previous = None, None
    for count in range(1, max_pages + 1):
        page = jin.page(name, schema, cursor)
        for item in page["items"]:
            row = normalize(item, feed)
            stamp = datetime.fromisoformat(row["published_at"])
            if previous is not None and stamp > previous:
                raise SyncError(f"{name} 未按发布时间倒序返回，无法可靠确认日期覆盖。")
            previous = stamp
            if lower <= stamp < upper:
                found[row["id"]] = row
        if previous is not None and previous < lower:
            return list(found.values()), count, "reached_earlier_date"
        if not page["has_more"]:
            return list(found.values()), count, "server_end"
        # 官方文档的示例字段是 next_offset，部分客户端文档写作 next_cursor；两者都接受。
        cursor = page.get("next_cursor") or page.get("next_offset")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise SyncError(f"{name} 缺少有效的下一页游标（next_offset / next_cursor）。")
        seen.add(cursor)
    raise SyncError(f"{name} 达到分页上限，尚未读完目标时间段。可用 --max-pages 调高上限。")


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
    return date.fromisoformat(value) + timedelta(days=1) if value else last


def store_articles(path: Path, rows: list[dict], first: date, last: date, stops: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        prepare_db(db)
        db.executemany("""
            INSERT INTO articles (id, feed, title, text, published_at, market_date, source_url)
            VALUES (:id, :feed, :title, :text, :published_at, :market_date, :source_url)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title, text=excluded.text,
              published_at=excluded.published_at, market_date=excluded.market_date,
              source_url=excluded.source_url
        """, rows)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        days = ((first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1))
        db.executemany("""
            INSERT OR REPLACE INTO sync_days (market_date, recorded_at, flash_stop, news_stop)
            VALUES (?, ?, ?, ?)
        """, ((day, now, stops["flash"], stops["news"]) for day in days))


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
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        # Serialize exports with sync writes so an older snapshot cannot replace a newer file.
        db.execute("BEGIN IMMEDIATE")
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["probe", "sync", "export", "archive-text"])
    parser.add_argument("--date", type=date.fromisoformat, help="UTC+8 date, YYYY-MM-DD")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--max-pages", type=int, default=100)
    parser.add_argument("--direct", action="store_true", help="Connect directly without the environment proxy")
    args = parser.parse_args()
    today = datetime.now(MARKET_TZ).date()
    day = args.date or today - timedelta(days=1)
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
        token = os.environ.get("JIN10_MCP_TOKEN", "").strip()
        if not token:
            raise SyncError("未配置 JIN10_MCP_TOKEN，请运行 setup_jin10.ps1。")
        with httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False,
                          trust_env=not args.direct) as client:
            jin = Jin10(token, client)
            jin.connect()
            schemas = jin.tools()
            missing = set(FEEDS.values()) - schemas.keys()
            if missing:
                raise SyncError("当前账号缺少接口：" + ", ".join(sorted(missing)))
            if args.action == "probe":
                if "resources" in jin.capabilities:
                    result = jin.request("resources/list", {})
                    print(f"resources/list 可读，首批 {len(result.get('resources', []))} 项。")
                for feed, name in FEEDS.items():
                    page = jin.page(name, schemas[name])
                    for item in page["items"]:
                        normalize(item, feed)
                    print(f"{name} 可读，首批 {len(page['items'])} 条。")
                return 0
            first = day if args.date else start_date(args.db, day)
            rows, stops, report = [], {}, {}
            for feed, name in FEEDS.items():
                items, pages, stop = collect(jin, feed, schemas[name], first, day, args.max_pages)
                rows.extend(items)
                stops[feed] = stop
                report[feed] = {"items": len(items), "pages": pages, "stop": stop}
        store_articles(args.db, rows, first, day, stops)
        archived = archive_flash_text(args.db, first, day)
        print(json.dumps({"from": first.isoformat(), "to": day.isoformat(), "feeds": report,
                          "flash_text_files": archived},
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
