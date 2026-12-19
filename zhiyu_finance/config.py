"""Every path and runtime setting the finance pipeline needs, in one place.

Nothing in this package hard-codes a directory: the database, the index, the two
model folders and the glossary are all resolved here and can be redirected with
environment variables (or a local ``config/.env`` file, which is git-ignored).

    ZHIYU_DATA_DIR     directory holding the SQLite files
    ZHIYU_SOURCE_DB    synchronized Jin10 news database
    ZHIYU_INDEX_DB     event-level search index built from the source database
    ZHIYU_EMBED_DIR    multilingual MiniLM encoder
    ZHIYU_GEN_DIR      Qwen instruct model used for answer generation
    ZHIYU_GLOSSARY     financial glossary JSON
    ZHIYU_RETRIEVAL_MODE  open-ended evidence ranking (legacy or bm25_rrf)
    ZHIYU_RERANK_MODE  optional field-based reordering (none or fields)
    ZHIYU_AUTO_SYNC_DAYS  legacy GUI auto-sync switch (0 disables)
"""

from __future__ import annotations

import os
from datetime import timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

PACKAGE_DIR = Path(__file__).resolve().parent
PACKAGED = (PACKAGE_DIR / "demo" / "fixtures" / "cpi_review.json").is_file()
ROOT = PACKAGE_DIR.parent
if PACKAGED:
    user_data = os.getenv("LOCALAPPDATA") if os.name == "nt" else os.getenv("XDG_DATA_HOME")
    ROOT = Path(user_data or Path.home() / ".local" / "share") / "zhiyu-finance-rag"

# Keep local configuration beside its tracked template.
load_dotenv(dotenv_path=ROOT / "config" / ".env")

# All news timestamps are normalized to UTC+8, matching the source feed.
MARKET_TZ = timezone(timedelta(hours=8))


def _path(value: str | None, default: Path) -> Path:
    """Treat an empty variable as unset so blank .env entries cannot break paths."""
    return Path(value) if value and value.strip() else default


def _count(value: str | None, default: int) -> int:
    try:
        return int(value) if value and value.strip() else default
    except ValueError:
        return default


DATA_DIR = _path(os.getenv("ZHIYU_DATA_DIR"), ROOT / "data")
SOURCE_DB = _path(os.getenv("ZHIYU_SOURCE_DB"), DATA_DIR / "jin10.sqlite3")
INDEX_DB = _path(os.getenv("ZHIYU_INDEX_DB"), DATA_DIR / "jin10_rag_events.sqlite3")
EMBED_DIR = _path(os.getenv("ZHIYU_EMBED_DIR"), ROOT / "models" / "multilingual-minilm")
GEN_DIR = _path(os.getenv("ZHIYU_GEN_DIR"), ROOT / "models" / "qwen-05b")
glossary_dir = PACKAGE_DIR / "glossary" if PACKAGED else DATA_DIR / "fincuge_wordfreq"
GLOSSARY_PATH = _path(os.getenv("ZHIYU_GLOSSARY"), glossary_dir / "维基金融词典Top500.json")

# Positive legacy settings enable automatic history scan and incremental catch-up.
AUTO_SYNC_DAYS = _count(os.getenv("ZHIYU_AUTO_SYNC_DAYS"), 7)
WINDOW_DAYS = 7
RERANK_MODE = os.getenv("ZHIYU_RERANK_MODE", "").strip().lower() or "none"
RETRIEVAL_MODE = os.getenv("ZHIYU_RETRIEVAL_MODE", "").strip().lower() or "legacy"

# Shipped demo corpus: synthetic snippets only, never the licensed feed.
DEMO_DIR = ROOT / "demo"
DEMO_FIXTURES = (PACKAGE_DIR / "demo" if PACKAGED else DEMO_DIR) / "fixtures"
DEMO_DB = DEMO_DIR / "jin10_demo.sqlite3"
DEMO_INDEX_DB = DEMO_DIR / "jin10_demo_events.sqlite3"
