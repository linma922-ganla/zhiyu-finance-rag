"""Entry point: desktop window, one-shot CLI question, or index preparation.

    python -m zhiyu_finance                                   # 桌面界面
    python -m zhiyu_finance --cli                             # 终端交互问答
    python -m zhiyu_finance --cli "昨日沪指收盘报多少点"        # 单次提问
    python -m zhiyu_finance --index-only                      # 只建索引
    python -m zhiyu_finance --demo --cli "..."                # 使用随包合成演示库
    python -m zhiyu_finance --source X.sqlite3 --index Y.sqlite3
    python -m zhiyu_finance --ingest sync [--date 2026-11-29] # 调用金十同步工具
    python -m zhiyu_finance --ingest sync --days 7            # 同步最近 7 天（含今天）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import DEMO_DB, DEMO_INDEX_DB, INDEX_DB, SOURCE_DB


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m zhiyu_finance", description="知域金融新闻 RAG")
    parser.add_argument("--cli", nargs="?", const="", metavar="问题",
                        help="在终端提问；只写 --cli 时进入交互模式")
    parser.add_argument("--index-only", action="store_true", help="只建立索引后退出")
    parser.add_argument("--reindex", action="store_true", help="忽略指纹强制重建索引")
    parser.add_argument("--demo", action="store_true", help="使用随包的合成演示库")
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--compatible", action="store_true",
                         help="CLI 使用 BM25 与显式配置的兼容模型服务，问题和证据会发送至该服务")
    backend.add_argument("--lightweight", action="store_true",
                        help="CLI 只读运行，使用规则和原文，无需下载模型或建立索引")
    parser.add_argument("--source", type=Path, help="新闻库 SQLite 路径")
    parser.add_argument("--index", type=Path, help="索引 SQLite 路径")
    parser.add_argument("--ingest", choices=["probe", "sync", "export", "archive-text"],
                        help="调用金十同步工具（需要 JIN10_MCP_TOKEN）")
    parser.add_argument("--date", help="配合 --ingest 使用的 UTC+8 日期")
    parser.add_argument("--days", type=int,
                        help="配合 --ingest sync：同步最近 N 天（含今天），例如 1 或 7")
    parser.add_argument("--max-pages", type=int, help="配合 --ingest 的分页上限")
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--direct", action="store_true", help="直连金十（默认）")
    network.add_argument("--proxy", action="store_true", help="金十新闻同步使用系统代理")
    parser.add_argument("--finance", action="store_true",
                        help="兼容旧工程命令，无实际作用（本仓库只做金融问答）")
    return parser


def resolve_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    """Pick the database pair, refusing combinations that would mix sources."""
    if args.demo and (args.source or args.index):
        raise SystemExit("--demo 不能与 --source / --index 同时使用。")
    if args.demo:
        return DEMO_DB, DEMO_INDEX_DB
    return args.source or SOURCE_DB, args.index or INDEX_DB


def run_cli(question: str | None, *, force: bool, index_only: bool,
            source: Path, index: Path, demo: bool, lightweight: bool = False,
            compatible: bool = False) -> None:
    from .finance_rag import FinanceRag, format_answer
    from .generator import LocalModelError

    if lightweight or compatible:
        from .snapshot import SnapshotRag
        from .compatible import ChatEndpoint
        endpoint = ChatEndpoint.configured() if compatible else None
        if endpoint and endpoint.remote:
            print("已启用外部模型，开放问题与召回原文会发送至配置的 HTTPS 服务。", file=sys.stderr)
        rag = SnapshotRag(source=source, demo=demo, completion=endpoint)
    else:
        rag = FinanceRag(source=source, index=index, demo=demo)
    result = None
    if question and not index_only and not force:
        result = rag.answer(question)
        stats = rag.stats
    else:
        stats = rag.refresh(force=force)
    if stats:
        detail = "只读模式" if lightweight or compatible else f"{stats['chunks']} 个索引分块"
        print(f"新闻库：{stats['articles']} 条原始记录，{detail}，"
              f"最新同步日 {stats['dates'][-1]}（UTC+8）。")
        if demo:
            print("提示：当前使用自编合成演示语料，回答只取自该语料。")
    if index_only:
        return
    if question:
        print(format_answer(result if result is not None else rag.answer(question)))
        return
    print("直接输入问题，输入 /exit 退出。")
    while True:
        try:
            query = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if query == "/exit":
            return
        if query:
            try:
                print(format_answer(rag.answer(query)))
            except LocalModelError as exc:
                print(str(exc), file=sys.stderr)


def run_ingest(args: argparse.Namespace) -> int:
    """Hand the request to the sync tool without duplicating its argument parsing."""
    from .jin10_ingest import main as ingest_main

    argv = [args.ingest]
    if args.date:
        argv += ["--date", args.date]
    if args.days is not None:
        argv += ["--days", str(args.days)]
    if args.source:
        argv += ["--db", str(args.source)]
    if args.max_pages is not None:
        argv += ["--max-pages", str(args.max_pages)]
    if args.direct:
        argv.append("--direct")
    elif args.proxy:
        argv.append("--proxy")
    original = sys.argv
    sys.argv = ["jin10_ingest", *argv]
    try:
        return ingest_main()
    finally:
        sys.argv = original


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    read_only = args.lightweight or args.compatible
    if read_only and (args.cli is None or args.ingest or args.index or args.index_only or args.reindex):
        parser.error("--lightweight 或 --compatible 请配合 --cli 使用，不能同时指定索引或同步选项。")
    if args.demo and args.ingest:
        parser.error("演示模式不支持金十同步工具。")
    if args.ingest:
        return run_ingest(args)

    source, index = resolve_paths(args)
    if args.cli is not None or args.index_only:
        from .finance_rag import EmptyCorpusError
        from .generator import LocalModelError

        try:
            if read_only and args.demo:
                from .snapshot import temporary_demo
                with temporary_demo() as temporary:
                    run_cli(args.cli or None, force=False, index_only=False,
                            source=temporary, index=index, demo=True, lightweight=args.lightweight,
                            compatible=args.compatible)
            else:
                run_cli(args.cli or None, force=args.reindex, index_only=args.index_only,
                        source=source, index=index, demo=args.demo, lightweight=args.lightweight,
                        compatible=args.compatible)
        except (EmptyCorpusError, LocalModelError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0

    from . import app

    app.run(force_reindex=args.reindex, source=source, index=index, demo=args.demo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
