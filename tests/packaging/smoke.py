"""Verify the installed wheel from outside the source checkout on Python 3.12."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import sysconfig
from contextlib import closing
from tempfile import TemporaryDirectory

from zhiyu_finance import config


def cli(name, *args):
    executable = Path(sysconfig.get_path("scripts")) / name
    if sys.platform == "win32":
        executable = executable.with_suffix(".exe")
    return subprocess.run([executable, *args], check=True, capture_output=True,
                          encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout


def main():
    assert config.PACKAGED
    assert not config.ROOT.is_relative_to(config.PACKAGE_DIR.parent)
    assert config.DEMO_DB.is_relative_to(config.ROOT)
    assert json.loads(config.GLOSSARY_PATH.read_text(encoding="utf-8"))
    with TemporaryDirectory() as directory:
        database = Path(directory) / "demo.sqlite3"
        cli("zhiyu-build-demo", "--anchor", "2026-11-30", "--out", database)
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("SELECT count(*) FROM articles").fetchone() == (13,)
    output = cli("zhiyu-finance", "--demo", "--cli",
                 "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？")
    for expected in ("XAUUSD", "+0.50%", "DXY", "-0.30%", "纳指期货（NQ）证据不足"):
        assert expected in output, expected
    print("Installed CLI replay, glossary, writable paths and 13-record demo passed.")


if __name__ == "__main__":
    main()
