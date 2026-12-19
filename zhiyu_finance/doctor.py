"""Offline preflight checks. Never sync news, contact a model or print credentials."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sqlite3
import sys

from . import config


def local_files(folder: Path, weights: tuple[str, ...]) -> bool:
    return ((folder / "config.json").is_file()
            and any((folder / name).is_file() for name in weights)
            and any((folder / name).is_file() for name in ("tokenizer.json", "tokenizer.model")))


def diagnose(mode: str, web: bool, source: Path) -> list[dict]:
    findings = []

    def check(item, valid, ok, help_text):
        findings.append({"item": item, "ok": bool(valid), "message": ok if valid else help_text})

    check("python", sys.version_info[:2] == (3, 12), "Python 3.12", "请使用 Python 3.12。")
    missing = [mod for mod in ("numpy", "langgraph", "pydantic", "httpx", "dotenv", "cryptography") if not find_spec(mod)]
    check("core", not missing, "已安装核心依赖", "缺少模块 " + ", ".join(missing) + "，请重新安装核心依赖。")
    check("glossary", config.GLOSSARY_PATH.is_file(), "词典文件存在", "请检查 ZHIYU_GLOSSARY。")
    if web:
        available = all(find_spec(mod) for mod in ("fastapi", "uvicorn"))
        check("web", available, "已安装 Web 依赖", "请安装 web 可选依赖。")
        assets = config.PACKAGE_DIR / "web_assets"
        check("ui", all((assets / name).is_file() for name in (
            "index.html", "mark.svg", "style.css", "app.js", "answer.js", "ui.js",
            "evaluation.js", "evaluation.json", "guide.js", "sync.js")), "页面资源齐全", "请重新安装含页面资源的软件包。")
    if missing:
        return findings

    from .finance_rag import EmptyCorpusError
    from .snapshot import SnapshotRag, temporary_demo

    try:
        with (temporary_demo() if mode == "demo" else nullcontext(source)) as path:
            rag = SnapshotRag(path, demo=mode == "demo")
            stats = rag.refresh()
            days = stats["dates"]
            check("database", True, f"{stats['articles']} 条记录，{len(days)} 个发布日期，最近 {days[-1]}", "")
            if mode == "demo":
                answer = rag.answer("美油和布油的收盘价分别是多少？")
                check("answer", answer["route"] == "verified_facts" and len(answer["sources"]) == 2,
                      "演示问答及两条引文可用", "演示问答未返回预期的双来源核验结果。")
                replay = rag.answer("2026年11月美国CPI公布后30分钟，现货黄金和美元指数怎么走？")
                check("review", replay["route"] == "cpi_review",
                      "CPI 离线复盘可用", "请检查合成快照和 LangGraph 依赖。")
    except (EmptyCorpusError, sqlite3.Error, OSError, ValueError, KeyError, ImportError, SystemExit):
        check("database", False, "", "新闻库、演示资源或依赖不可用，请检查文件与权限。")
    if mode == "local":
        check("models", all(find_spec(m) for m in ("torch", "transformers", "sentence_transformers")),
              "已安装本地模型依赖", "请安装 local-models 可选依赖。")
        check("embedding", local_files(config.EMBED_DIR, ("model.safetensors", "pytorch_model.bin")),
              "嵌入模型文件存在", "请检查 ZHIYU_EMBED_DIR。")
        check("generation", local_files(config.GEN_DIR, ("model.safetensors", "model.safetensors.index.json")),
              "生成模型文件存在", "请检查 ZHIYU_GEN_DIR。")
        same = source.exists() and config.INDEX_DB.exists() and source.samefile(config.INDEX_DB)
        check("index", not same and config.INDEX_DB.resolve() != source.resolve(), "数据与索引路径分离",
              "新闻库与索引不能指向同一文件。")
    if mode == "compatible":
        from .compatible import ChatEndpoint
        from .generator import LocalModelError
        try:
            remote = ChatEndpoint.configured().remote
            check("endpoint", True, "外部 HTTPS 模型已启用" if remote else "使用回环地址的模型", "")
        except LocalModelError as error:
            check("endpoint", False, "", str(error))
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线检查运行环境、语料与模型文件，不请求外部服务。")
    parser.add_argument("--mode", choices=("demo", "snapshot", "local", "compatible"),
                        default=os.getenv("ZHIYU_WEB_MODE", "demo"))
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--source", type=Path, default=config.SOURCE_DB)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    checks = diagnose(args.mode, args.web, args.source)
    ok = all(row["ok"] for row in checks)
    if args.json:
        print(json.dumps({"mode": args.mode, "ok": ok, "checks": checks}, ensure_ascii=False))
    else:
        for row in checks:
            print("[通过]" if row["ok"] else "[失败]", row["item"], row["message"])
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
