"""Every path and runtime setting the finance pipeline needs, in one place.

Nothing in this package hard-codes a directory: the database, the index, the two
model folders and the glossary are all resolved here and can be redirected with
environment variables (or a local ``.env`` file, which is git-ignored).

    ZHIYU_DATA_DIR     directory holding the SQLite files
    ZHIYU_SOURCE_DB    synchronized Jin10 news database
    ZHIYU_INDEX_DB     event-level search index built from the source database
    ZHIYU_EMBED_DIR    multilingual MiniLM encoder
    ZHIYU_GEN_DIR      Qwen instruct model used for answer generation
    ZHIYU_GLOSSARY     financial glossary JSON
"""

from __future__ import annotations

import os
from datetime import timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent

# The .env file sits next to this module; it is optional and never committed.
load_dotenv(dotenv_path=ROOT / ".env")

# All news timestamps are normalized to UTC+8, matching the source feed.
MARKET_TZ = timezone(timedelta(hours=8))


def _path(value: str | None, default: Path) -> Path:
    """Treat an empty variable as unset so blank .env entries cannot break paths."""
    return Path(value) if value and value.strip() else default


DATA_DIR = _path(os.getenv("ZHIYU_DATA_DIR"), ROOT / "data")
SOURCE_DB = _path(os.getenv("ZHIYU_SOURCE_DB"), DATA_DIR / "jin10.sqlite3")
INDEX_DB = _path(os.getenv("ZHIYU_INDEX_DB"), DATA_DIR / "jin10_rag_events.sqlite3")
EMBED_DIR = _path(os.getenv("ZHIYU_EMBED_DIR"), ROOT / "models" / "multilingual-minilm")
GEN_DIR = _path(os.getenv("ZHIYU_GEN_DIR"), ROOT / "models" / "qwen-05b")
GLOSSARY_PATH = _path(
    os.getenv("ZHIYU_GLOSSARY"), DATA_DIR / "fincuge_wordfreq" / "维基金融词典Top500.json"
)

# Shipped demo corpus: synthetic snippets only, never the licensed feed.
DEMO_DIR = ROOT / "demo"
DEMO_DB = DEMO_DIR / "jin10_demo.sqlite3"
DEMO_INDEX_DB = DEMO_DIR / "jin10_demo_events.sqlite3"
