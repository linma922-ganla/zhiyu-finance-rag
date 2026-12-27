"""Local public exercises and an isolated, invitation-only annotation service."""
import argparse
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .meta.ballots import Conflict, Denied, Invalid, Store
from .meta.contracts import Candidate, indexed, parse_json

ASSETS = Path(__file__).with_name("web_assets")
DEFAULT_DB = Path.home() / ".zhiyu_finance" / "practice.sqlite3"
LOCAL = {"localhost", "127.0.0.1", "::1"}
API = "/api/annotation"
PRACTICE = [
    ("云岑公司实际回购了多少钱？", ["董事会通过回购方案，拟回购不超过 6 亿元，尚未披露执行进度。"],
     "公司已回购 6 亿元。", [1]),
    ("远汀公司上半年研发费用折合多少亿元？", ["上半年研发费用为 8,500 万元。"],
     "上半年研发费用为 0.85 亿元。", [1]),
    ("岩舟公司第三季度的海外订单有多少？", ["第三季度新增订单合计 42 亿元，未披露境内外拆分。"],
     "材料只给出了总额，无法确定海外订单金额。", [1]),
    ("青禾公司 4 月出口多少台？", ["4 月总销量为 3,600 台。", "4 月出口 720 台。"],
     "4 月出口 720 台。", [1]),
]


def exercises():
    return [Candidate(case_id=f"A{i:02}", question=q, answer=a, citations=refs,
                      evidence=[dict(ref=n, text=t) for n, t in enumerate(items, 1)])
            for i, (q, items, a, refs) in enumerate(PRACTICE, 1)]


def outside_repo(path):
    path = path.expanduser().resolve()
    if path.is_relative_to(ASSETS.parent.parent) or any((p / ".git").exists() for p in path.parents):
        raise ValueError("请把标注库和导出文件放在仓库外。")
    return path


def install_annotations(app, *, db=None, candidates=None, split=None):
    private = candidates is not None
    tasks = candidates if private else exercises()
    cookie = "zhiyu_invite" if private else "zhiyu_practice"
    v2 = split is not None
    api = "/api/panel" if v2 else API
    if v2:
        from . import web_panel
        from .meta.panel import Panel
        cookie += "_v2"

    @lru_cache(maxsize=1)
    def store():
        path = outside_repo(db or DEFAULT_DB)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if v2:
            if private:
                return Panel(path, tasks, split=split)
            return web_panel.Practice(path.with_name(path.name + ".v2"), tasks)
        return Store(path, tasks)

    @app.get("/annotate/v2" if v2 and not private else "/annotate", include_in_schema=False)
    def page():
        return FileResponse(ASSETS / ("panel.html" if v2 else "annotate.html"))

    def handle(request, action, data):
        host = request.url.hostname
        if not private and (host not in LOCAL or not request.client
                            or request.client.host not in {"127.0.0.1", "::1"}):
            raise HTTPException(403, "公开工作台不接收标注。请使用独立标注服务或本机工作台。")
        secure = request.url.scheme == "https" or host not in LOCAL
        scheme = "https" if secure else "http"
        h = request.headers
        if (h.get("x-zhiyu-client") != "annotation"
                or h.get("origin") != f"{scheme}://{request.url.netloc}"
                or h.get("sec-fetch-site", "same-origin") != "same-origin"):
            raise HTTPException(403, "请从标注页重新打开。")
        token = request.cookies.get(cookie, "")
        if action == "leave":
            response = JSONResponse({})
            response.delete_cookie(cookie, path=api)
            return response
        if action == "start":
            if private:
                token = data.get("code")
                if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
                    raise Denied()
            else:
                if data:
                    raise Invalid()
                token = store().issue()
        elif action == "load" and not token:
            return JSONResponse(dict(private=private, state=None))
        elif action not in {"load", "save", "submit"} and not (v2 and private and action == "freeze"):
            raise HTTPException(404, "未知操作。")
        if not token:
            raise Denied()
        # A different tab may have switched invitations since this page was loaded.
        session = sha256(("tab:" + token).encode()).hexdigest()
        if action == "freeze":
            if data.get("session") != session or set(data) != {"session", "revision"}:
                raise Conflict()
            return JSONResponse(dict(state=web_panel.view(store().freeze(token, data["revision"]), tasks)))
        if action in {"save", "submit"}:
            if data.get("session") != session:
                raise Conflict()
            if (set(data) != {"revision", "answers", "session"}
                    or type(data["revision"]) is not int or not isinstance(data["answers"], dict)):
                raise Invalid()
            state = store().save(token, data["revision"], data["answers"], submit=action == "submit")
            return JSONResponse(dict(state=web_panel.view(state, tasks) if v2 else state))
        state = store().read(token)
        by_id = {t.case_id: t.model_dump() for t in tasks}
        result = dict(private=private, session=session, state=state,
                      cases=[by_id[k] for k in state.get("case_order", by_id)])
        if v2:
            result.update(schema=web_panel.schema(), state=web_panel.view(state, tasks))
        response = JSONResponse(result)
        if action == "start":
            response.set_cookie(cookie, token, path=api, httponly=True, samesite="strict",
                                secure=secure, max_age=30 * 86400)
        return response

    @app.post(api + "/{action}", include_in_schema=False)
    async def dispatch(action: str, request: Request):
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise HTTPException(415, "请使用标注页面。")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > (4_096_000 if v2 else 512_000):
                raise HTTPException(413, "标注内容过长，请缩短理由。")
            raw.extend(chunk)
        try:
            data = parse_json(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise Invalid()
            return await run_in_threadpool(handle, request, action, data)
        except Denied:
            raise HTTPException(401, "个人链接无效或已更换批次，请重新打开邀请。") from None
        except Conflict:
            if v2:
                raise HTTPException(409, "进度或批次状态已变化。请复制未保存的理由并刷新，检查是否已交齐或仍有待讨论题。") from None
            raise HTTPException(409, "其他页面已更新进度或切换了用户。请先复制未保存的理由，再刷新页面。") from None
        except (Invalid, ValueError, RecursionError):
            if v2:
                raise HTTPException(422, "评分不完整或引用不匹配。请核对题号、分数、错误类型和分项。") from None
            raise HTTPException(422, "请检查每题判断和理由，理由最多 300 字。") from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, "暂时无法读写标注库，请稍后重试或联系维护者。") from None


def standalone(db, candidates, host="localhost", *, split=None):
    """Never expose chat, synchronization, administrative or export endpoints."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[host, "127.0.0.1", "localhost"])

    @app.middleware("http")
    async def protect(request, call_next):
        response = await call_next(request)
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'self'; base-uri 'none'; "
                                 "frame-ancestors 'none'; object-src 'none'; form-action 'none'"})
        return response

    @app.get("/assets/{name}")
    def assets(name: str):
        if name not in {"annotate.js", "annotate.css", "panel.css", "panel.js", "mark.svg"}:
            raise HTTPException(404)
        return FileResponse(ASSETS / name)

    install_annotations(app, db=db, candidates=candidates, split=split)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, help="只读 Candidate 格式的 inputs.jsonl")
    parser.add_argument("--db", type=Path, help="仓库外专用 SQLite 文件")
    parser.add_argument("--panel", choices=["dev", "selection", "blind"],
                        help="启用 V2 双标与仲裁，三种用途共用同一专用库以检测重复")
    commands = parser.add_subparsers(dest="action", required=True)
    issue = commands.add_parser("issue")
    issue.add_argument("--count", type=int)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8010)
    serve.add_argument("--host", default="localhost", help="可信反向代理域名，不含协议和端口")
    export = commands.add_parser("export")
    export.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.panel and (not args.inputs or not args.db or getattr(args, "count", None) is not None):
        parser.error("V2 需 --inputs 与 --db，每批固定两位标注员和一位仲裁员，不指定 --count。")
    if not (args.inputs and args.db) and (args.action != "export" or args.inputs or args.db):
        parser.error("独立批次需同时指定 --inputs 与 --db。仅导出本地公开练习时省略两项。")
    try:
        tasks = list(indexed(args.inputs, Candidate).values()) if args.inputs else exercises()
        db = outside_repo(args.db or DEFAULT_DB)
        if not 1 <= len(tasks) <= 200 or any(len(t.case_id) > 128 for t in tasks):
            parser.error("请分为每批 1–200 题，题号不超过 128 字符。")
        if args.action == "issue":
            if args.panel:
                from .meta.panel import Panel
                db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                public = exercises()
                dev = ASSETS.parent.parent / "tests/meta_eval/fixtures/dev/inputs.jsonl"
                if args.panel != "dev" and dev.is_file():
                    public.extend(indexed(dev, Candidate).values())
                links = Panel(db, tasks, split=args.panel).issue(public_examples=public)
                for role, token in links.items():
                    print(f"{role}\t/annotate#invite={token}")
                return
            if args.count is None:
                args.count = 1
            if not 1 <= args.count <= 100:
                parser.error("每次可生成 1–100 个个人码。")
            db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            store = Store(db, tasks)
            for _ in range(args.count):
                print("/annotate#invite=" + store.issue())
        elif not db.is_file():
            parser.error("未找到标注库，请先生成邀请或开始练习。")
        elif args.action == "serve":
            import uvicorn
            if not re.fullmatch(r"[A-Za-z0-9.-]+", args.host):
                parser.error("请提供明确的主机名。")
            uvicorn.run(standalone(db, tasks, args.host, split=args.panel), host="127.0.0.1", port=args.port,
                        proxy_headers=False, access_log=False)
        elif args.panel:
            from .meta.panel import Panel
            snapshot = Panel(db, tasks, split=args.panel).snapshot()
            with outside_repo(args.out).open("x", encoding="utf-8") as out:
                json.dump(snapshot, out, ensure_ascii=False, indent=2)
            print("已导出冻结版本", snapshot["digest"])
        else:
            rows = Store(db, tasks).submissions()
            with outside_repo(args.out).open("x", encoding="utf-8") as out:
                for row in rows:
                    record = dict(kind="private" if args.inputs else "practice", **row)
                    out.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"已导出 {len(rows)} 份提交，尚未裁决。")
    except (Conflict, Invalid):
        parser.error("批次已分配、与公开题或其他分区重合，或尚无有效的冻结版本。请核对原题包与分区。")
    except (OSError, sqlite3.Error, ValueError):
        parser.error("请检查题包、标注库、文件权限及输出路径。输出须为仓库外的新文件。")


if __name__ == "__main__":
    main()
