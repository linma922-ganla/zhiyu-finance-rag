"""Create or extend a local corpus from UTF-8 JSON Lines or CSV. No network."""
import argparse
from contextlib import closing
import csv
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .config import DEMO_DB, MARKET_TZ
from .jin10_ingest import prepare_db, news_writer, SyncError
from . import sync_ledger


LIMIT = 16 * 1024 * 1024
REQUIRED = {"published_at", "text"}


class Article(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    published_at: str = Field(min_length=1, max_length=48)
    text: str = Field(min_length=1, max_length=32000)
    title: str = Field(default="", max_length=300)
    feed: Literal["flash", "news"] = "flash"

    def record(self):
        when = datetime.fromisoformat(self.published_at)
        if when.utcoffset() is None:
            raise ValueError("timezone required")
        if "\0" in self.title + self.text:
            raise ValueError("NUL in content")
        stamp = when.astimezone(MARKET_TZ)
        fields = (self.feed, self.title, self.text, stamp.isoformat(), stamp.date().isoformat())
        digest = sha256(json.dumps(fields, ensure_ascii=False).encode("utf-8")).hexdigest()
        return ("local:" + digest, *fields, "")


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def rows(stream, suffix):
    if suffix == ".csv":
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames or []
        if (len(fields) != len(set(fields)) or not REQUIRED.issubset(fields)
                or not set(fields).issubset(Article.model_fields)):
            raise ValueError("CSV 表头应包含 published_at 和 text，可选 title、feed，列名不能重复。")
        for row in reader:
            yield reader.line_num, row
    else:
        for n, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                yield n, json.loads(line, object_pairs_hook=unique_fields)
            except (ValueError, RecursionError):
                raise ValueError(f"第 {n} 行 JSON 无效或含重复字段。") from None


def merge_stream(stream, suffix: str, out: Path) -> dict:
    """Append only authorized records. A file makes no claims about scan coverage."""
    if out.resolve() == DEMO_DB.resolve():
        raise ValueError("不能追加到演示库。")
    if suffix not in {".csv", ".jsonl"}:
        raise ValueError("仅支持 CSV 或 JSONL 文件。")
    out.parent.mkdir(parents=True, exist_ok=True)
    with news_writer(out, initialize=True) as db:
        return _insert(db, stream, suffix)


def _insert(db, stream, suffix):
    supplied = added = 0
    touched = set()
    for n, raw in rows(stream, suffix):
        try:
            item = Article.model_validate(raw).record()
        except (ValidationError, ValueError, OverflowError):
            raise ValueError(f"第 {n} 行字段无效，请检查正文、类型和带时区的 ISO 日期。") from None
        supplied += 1
        ident, feed, title, text, published, day, _ = item
        # Deduplicate exact imports against both local: and official jin10: IDs.
        if db.execute("""SELECT 1 FROM articles WHERE market_date=? AND published_at=?
                         AND feed=? AND title=? AND text=? LIMIT 1""",
                      (day, published, feed, title, text)).fetchone():
            continue
        added += db.execute("INSERT OR IGNORE INTO articles VALUES (?, ?, ?, ?, ?, ?, ?)", item).rowcount
        touched.add(day)
    if not supplied:
        raise ValueError("文件没有可导入的新闻。")
    if added:
        stamp = datetime.now(MARKET_TZ).isoformat()
        db.executemany("""INSERT OR IGNORE INTO sync_days VALUES (?, ?, 'manual_import', 'manual_import')""",
                       ((day, stamp) for day in touched))
        sync_ledger.revision(db)
    return {"articles": added, "duplicates": supplied - added, "days": len(touched)}


def populate(db: sqlite3.Connection, source: Path):
    prepare_db(db)
    with source.open("r", encoding="utf-8-sig", newline="") as stream:
        return _insert(db, stream, source.suffix.lower())


def import_news(source: Path, out: Path, *, merge=False) -> dict:
    if not merge and (out.exists() or out.is_symlink()):
        raise FileExistsError("目标已存在，请使用新文件名。")
    if source.suffix.lower() not in {".csv", ".jsonl"}:
        raise ValueError("仅支持 CSV 或 JSONL 文件。")
    if not source.is_file() or source.stat().st_size > LIMIT:
        raise ValueError("请使用不超过 16 MiB 的本地文件。")
    if merge:
        with source.open("r", encoding="utf-8-sig", newline="") as stream:
            return merge_stream(stream, source.suffix.lower(), out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=out.parent, prefix=".zhiyu-", suffix=".db", delete=False) as file:
        temporary = Path(file.name)
    try:
        with closing(sqlite3.connect(temporary)) as db, db:
            report = populate(db, source)
        # Publish only a complete closed database. A concurrent creator wins safely.
        out.hardlink_to(temporary)
        return report
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="用个人新闻 CSV 或 JSONL 新建快照或追加记录")
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--merge", action="store_true", help="追加到指定新闻库，不替换旧数据或认证覆盖区间")
    args = parser.parse_args(argv)
    try:
        report = import_news(args.source, args.out, merge=args.merge)
    except FileExistsError:
        parser.error("目标已存在，请使用新文件名。")
    except (csv.Error, UnicodeError):
        parser.error("文件格式错误，请使用 UTF-8 编码并检查 CSV 引号。")
    except ValueError as error:
        parser.error(str(error))
    except (OSError, sqlite3.Error, SyncError):
        parser.error("未能保存快照，请检查读写权限、磁盘空间和目标文件系统的硬链接支持。")
    print(f"已导入 {report['articles']} 条消息，涉及 {report['days']} 天，跳过 {report['duplicates']} 条重复记录。")


if __name__ == "__main__":
    main()
