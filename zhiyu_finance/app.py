# -*- coding: utf-8 -*-
"""企业微信风格客服聊天界面 —— 金融新闻问答的图形界面。

界面只服务金融链路：后台预热时建立事件级新闻索引，问答显示检索进度、最终答案和引用。

单独运行（等价于 python -m zhiyu_finance）：

    python -m zhiyu_finance.app
    python -m zhiyu_finance.app --demo

界面遵循四条硬约束：

1. 启动程序时**先出界面**；模型加载、建库、检索、生成全部丢进后台线程，
   所以窗口是"秒开"的，不会卡在白屏等模型。
2. 后台的终端输出（print、模型进度条、警告、traceback）一律重定向到 logs/app.log。
3. 界面只有一个聊天窗口：左边机器人头像 + 白色气泡，右边我的头像 + 蓝色气泡，
   底部是一条仿企业微信的输入栏（圆角输入框 + 发送按钮）。
4. 等待气泡显示检索命中的证据条数，保留分块和相似度等调试细节在后台。

界面本身不读环境变量里的库路径，由命令行入口通过参数传入，避免两个入口各解释一遍。
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import traceback
import webbrowser

from .config import ROOT

# ======================================================================
# 0. 先静音，再谈别的
#    必须在 import 任何重家伙（torch / transformers）之前做完，
#    否则 transformers 会在 import 阶段就把 tqdm 进度条挂到 stderr 上。
# ======================================================================
LOG_DIR = ROOT / "logs"
os.makedirs(LOG_DIR, exist_ok=True)
LOG_PATH = os.path.join(LOG_DIR, "app.log")

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
os.environ["TQDM_DISABLE"] = "1"
os.environ["TRANSFORMERS_VERBOSITY"] = "error"
os.environ["TOKENIZERS_PARALLELISM"] = "false"

# 全局持有这个文件对象，别让它被 GC 掉（sys.stdout 会变成悬空引用）
_LOG_STREAM = open(LOG_PATH, "a", encoding="utf-8", buffering=1)


def silence_background() -> None:
    """把后台线程里的一切输出引到日志文件，界面上不露一个字符。"""
    sys.stdout = _LOG_STREAM
    sys.stderr = _LOG_STREAM


silence_background()

import tkinter as tk                      # noqa: E402
from tkinter import font as tkfont        # noqa: E402
from tkinter import ttk                   # noqa: E402


def _enable_hidpi() -> None:
    """让 Windows 按物理像素渲染，否则 150% 缩放下字会发虚。"""
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)   # Win 8.1+
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()        # 老系统兜底
    except Exception:
        pass


# ======================================================================
# 1. 配色与文案
# ======================================================================
class Theme:
    CHAT_BG      = "#EDEDED"   # 聊天区底色
    HEADER_BG    = "#F7F7F7"
    HEADER_LINE  = "#E4E4E4"
    TITLE_FG     = "#1A1A1A"
    SUB_FG       = "#9A9A9A"
    ONLINE_DOT   = "#07C160"
    OFFLINE_DOT  = "#C9C9C9"

    BOT_BUBBLE   = "#FFFFFF"   # 机器人气泡：白底深字
    BOT_FG       = "#1A1A1A"
    ME_BUBBLE    = "#2E7DFF"   # 我的气泡：企业微信蓝底白字
    ME_FG        = "#FFFFFF"
    TYPING_FG    = "#9A9A9A"
    ERROR_FG     = "#8A8A8A"

    COMPOSER_BG  = "#FFFFFF"
    FIELD_BG     = "#F2F3F5"
    FIELD_FG     = "#1A1A1A"
    PLACEHOLDER  = "#B8BCC4"
    BTN_BG       = "#2E7DFF"
    BTN_HOVER    = "#4A90FF"
    BTN_DOWN     = "#1F6BE0"
    BTN_FG       = "#FFFFFF"

    AVATAR_BOT   = "#2E7DFF"
    AVATAR_ME    = "#FF9F0A"
    AVATAR_FG    = "#FFFFFF"

    MENU_BG      = "#FFFFFF"
    LINK_FG      = "#2E7DFF"
    DANGER_FG    = "#D03050"
    SYNC_FG      = "#5A5A5A"
    SYNC_HOVER   = "#2E7DFF"


BOT_NAME = "知域 RAG · 金融新闻库"
WELCOME = "你好，我是金融新闻助手。可以按日期、品种或栏目提问，我会给出文字答案；证据不足时会说明原因。"


def _friendly_error(exc: BaseException) -> str:
    """把技术异常翻译成一句客服口吻的话。细节只进日志，不进界面。"""
    msg = f"{type(exc).__name__}: {exc}"
    low = msg.lower()
    from .finance_rag import EmptyCorpusError
    from .generator import LocalModelError

    if isinstance(exc, (EmptyCorpusError, LocalModelError)):
        return str(exc)
    if "out of memory" in low or "cuda" in low:
        return "抱歉，本机显存不足，可以先设置 ZHIYU_GEN_DEVICE=cpu 再用。"
    return "抱歉，这个问题我暂时答不上来，请换一种问法试试。"


# ======================================================================
# 2. 界面
# ======================================================================
class ChatApp:
    """极简客服聊天窗口：标题栏 + 聊天记录 + 输入栏，没有别的东西。"""

    def __init__(self, start_backend: bool = True, force_reindex: bool = False,
                 source=None, index=None, demo: bool = False) -> None:
        self.force_reindex = force_reindex
        self.source = source
        self.index = index
        self.demo = demo
        self.bot_name = BOT_NAME

        self.root = tk.Tk()
        self.root.title(self.bot_name + " · 纯文字问答")
        self.root.configure(bg=Theme.CHAT_BG)
        self.root.minsize(self._s(380), self._s(460))

        # ---- 缩放：150% 缩放下所有尺寸跟着放大，字体用像素单位 ----
        dpi = float(self.root.winfo_fpixels("1i"))
        self.scale = min(max(dpi / 96.0, 0.8), 3.0)

        self._init_fonts()
        self._init_metrics()

        # ---- 状态 ----
        self.messages: list[dict] = []
        self.typing_msgs: dict[int, int] = {}   # task_id -> messages 下标
        self._next_tid = 0
        self.ui_q: queue.Queue = queue.Queue()
        self.task_q: queue.Queue = queue.Queue()
        self._last_canvas_w = -1
        self._field_h = -1
        self._in_resize = False
        self._placeholder_on = False
        self._btn_state = "normal"

        # ---- 同步与授权状态 ----
        self.syncing = False
        self._rag = None
        self._token_win = None
        self._pending_days = None   # 授权完成后要跑的天数

        self._build_header()
        self._build_chat()
        self._build_composer()
        self._layout_window()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # 先渲染一次（这时候 canvas 宽度还没定，Configure 里会再补一次）
        self.root.update_idletasks()
        self._add_message("bot", WELCOME + ("（当前为自编合成演示语料）" if self.demo else ""))
        self._show_placeholder()

        self.root.after(60, self._poll_ui)
        self.root.after(800, self._startup_check)
        self.root.focus_force()

        if start_backend:
            threading.Thread(target=self._worker_loop, daemon=True).start()

    # ------------------------------------------------------------------
    # 缩放与字体
    # ------------------------------------------------------------------
    def _s(self, v: float) -> int:
        """把设计稿上的数值换算成当前 DPI 下的像素。"""
        return max(1, int(round(v * getattr(self, "scale", 1.0))))

    def _init_fonts(self) -> None:
        fams = set(tkfont.families(self.root))
        family = next(
            (f for f in ("Microsoft YaHei UI", "Microsoft YaHei", "微软雅黑", "Segoe UI")
             if f in fams),
            "TkDefaultFont",
        )
        self.f_title = tkfont.Font(root=self.root, family=family, size=-self._s(16), weight="bold")
        self.f_sub = tkfont.Font(root=self.root, family=family, size=-self._s(11))
        self.f_msg = tkfont.Font(root=self.root, family=family, size=-self._s(15))
        self.f_avatar = tkfont.Font(root=self.root, family=family, size=-self._s(13), weight="bold")
        self.f_input = tkfont.Font(root=self.root, family=family, size=-self._s(15))
        self.f_btn = tkfont.Font(root=self.root, family=family, size=-self._s(14), weight="bold")

    def _init_metrics(self) -> None:
        self.PAD = self._s(16)          # 聊天区左右留白
        self.AV = self._s(38)           # 头像直径
        self.GAP = self._s(10)          # 头像与气泡间距
        self.BPX = self._s(13)          # 气泡内水平内边距
        self.BPY = self._s(10)          # 气泡内垂直内边距
        self.MGAP = self._s(18)         # 消息之间的间距
        self.RADIUS = self._s(9)        # 气泡圆角
        self.LINE_H = self.f_input.metrics("linespace")
        self.FIELD_PAD_X = self._s(12)
        self.FIELD_PAD_Y = self._s(9)
        self.BTN_W = self._s(72)
        self.BTN_H = self._s(38)

    def _layout_window(self) -> None:
        w, h = self._s(500), self._s(740)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = min(w, sw - self._s(40)), min(h, sh - self._s(80))
        x = (sw - w) // 2
        y = (sh - h) // 3
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    # ------------------------------------------------------------------
    # 顶部标题栏
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        bar = tk.Frame(self.root, bg=Theme.HEADER_BG)
        bar.pack(side="top", fill="x")

        inner = tk.Frame(bar, bg=Theme.HEADER_BG)
        inner.pack(fill="x", pady=self._s(9))

        tk.Label(inner, text=self.bot_name, font=self.f_title,
                 bg=Theme.HEADER_BG, fg=Theme.TITLE_FG).pack()

        # 右上角唯一的入口：更新数据与授权，都在这个弹出菜单里
        self._sync_btn = tk.Label(inner, text="同步 ▾", font=self.f_sub, bg=Theme.HEADER_BG,
                                  fg=Theme.SYNC_FG, cursor="hand2", padx=self._s(6))
        self._sync_btn.place(relx=1.0, rely=0.5, anchor="e", x=-self._s(8))
        self._sync_btn.bind("<Button-1>", self._post_sync_menu)
        self._sync_btn.bind("<Enter>", lambda e: self._sync_btn.configure(fg=Theme.SYNC_HOVER))
        self._sync_btn.bind("<Leave>", lambda e: self._sync_btn.configure(fg=Theme.SYNC_FG))

        line = tk.Frame(inner, bg=Theme.HEADER_BG)
        line.pack(pady=(self._s(2), 0))
        self._dot = tk.Canvas(line, width=self._s(9), height=self._s(9),
                              bg=Theme.HEADER_BG, highlightthickness=0)
        self._dot.pack(side="left", padx=(0, self._s(4)))
        self._dot_id = self._dot.create_oval(0, 0, self._s(9), self._s(9),
                                             fill=Theme.OFFLINE_DOT, outline=Theme.OFFLINE_DOT)
        self._status = tk.Label(line, text="正在启动…", font=self.f_sub,
                                bg=Theme.HEADER_BG, fg=Theme.SUB_FG)
        self._status.pack(side="left")

        tk.Frame(bar, height=1, bg=Theme.HEADER_LINE).pack(fill="x")

    def _set_status(self, text: str, online: bool) -> None:
        self._status.configure(text=text)
        color = Theme.ONLINE_DOT if online else Theme.OFFLINE_DOT
        self._dot.itemconfigure(self._dot_id, fill=color, outline=color)

    # ------------------------------------------------------------------
    # 同步入口：更新 1 日 / 近 7 日、授权设置、状态
    # ------------------------------------------------------------------
    def _startup_check(self) -> None:
        """第一次打开且还没授权时，把接入引导摆到用户面前。"""
        if self.demo:
            return
        from .credentials import status

        if not status()["configured"]:
            self._open_token_dialog(
                first_run=True,
                reason="还没有配置金十 Token。填好之后会自动同步最近 7 天的数据；"
                       "也可以先点「稍后再说」，用已有的本地库问答。",
            )

    def _post_sync_menu(self, _event=None) -> None:
        from .config import WINDOW_DAYS

        menu = tk.Menu(self.root, tearoff=0, font=self.f_sub, bg=Theme.MENU_BG,
                       fg=Theme.TITLE_FG, activebackground=Theme.BTN_BG,
                       activeforeground=Theme.BTN_FG, bd=0, relief="flat",
                       activeborderwidth=0)
        menu.add_command(label="更新 1 日数据", command=lambda: self._request_sync(1))
        menu.add_command(label=f"更新近 {WINDOW_DAYS} 日数据",
                         command=lambda: self._request_sync(WINDOW_DAYS))
        menu.add_separator()
        menu.add_command(label="金十授权设置…", command=lambda: self._open_token_dialog())
        menu.add_command(label="查看同步状态", command=self._show_sync_status)
        menu.update_idletasks()
        x = self._sync_btn.winfo_rootx() + self._sync_btn.winfo_width() - menu.winfo_reqwidth()
        y = self._sync_btn.winfo_rooty() + self._sync_btn.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _request_sync(self, days: int) -> None:
        if self.demo:
            self._add_message("bot", "当前是演示库模式，只含自编合成语料，不能同步真实数据。"
                                     "请用 python -m zhiyu_finance 启动正式库。", kind="error")
            return
        if self.syncing:
            self._add_message("bot", "上一轮同步还没结束，等它跑完再点。", kind="error")
            return
        from .credentials import status

        if not status()["configured"]:
            self._pending_days = days
            self._open_token_dialog(
                reason=f"同步需要金十授权。填好 Token 后会立刻同步最近 {days} 天的数据。",
            )
            return
        self._start_sync(days)

    def _start_sync(self, days: int) -> None:
        self.syncing = True
        idx = self._add_message("bot", f"正在同步最近 {days} 天的数据…（期间提问会排队）",
                                kind="typing")
        self._set_status(f"正在同步 {days} 天数据…", online=True)
        self.task_q.put(("sync", (days, idx)))

    def _finish_sync(self, idx: int, text: str, error: bool) -> None:
        self.syncing = False
        if 0 <= idx < len(self.messages):
            self.messages[idx] = {
                "role": "bot", "text": text, "kind": "error" if error else "normal",
            }
            self._render(scroll_to_end=True)
        else:
            self._add_message("bot", text, kind="error" if error else "normal")
        online = bool(self._rag and self._rag.days)
        self._set_status("在线" if online else "待准备", online=online)

    def _maybe_auto_sync(self) -> None:
        """启动时若库里落后，先补数据再建索引。失败不阻断界面。"""
        from .config import AUTO_SYNC_DAYS, SOURCE_DB

        if AUTO_SYNC_DAYS <= 0:
            return
        from . import credentials
        from . import jin10_ingest

        if not credentials.has_token():
            return
        target = self.source or SOURCE_DB
        if not jin10_ingest.needs_sync(target):
            return
        self.ui_q.put(("syncing", None, AUTO_SYNC_DAYS))
        try:
            report = jin10_ingest.sync(target, days=AUTO_SYNC_DAYS)
        except jin10_ingest.Jin10AuthError as exc:
            self.ui_q.put(("auth_required", AUTO_SYNC_DAYS, str(exc)))
            return
        except Exception as exc:
            self._log(f"[{_now()}] 自动补数据失败:\n{traceback.format_exc()}")
            self.ui_q.put(("auto_sync_note", None,
                           f"自动补数据没有成功：{self._describe_sync_error(exc)} 先用本地已有内容回答。"
                           "可以在右上角「同步」菜单里手动重试。"))
            return
        self._log(f"[{_now()}] 自动补数据完成：{report}")
        self.ui_q.put(("auto_sync_note", None,
                       self._format_sync_report(report, "接着重建索引，请稍候。")))

    def _make_rag(self):
        from .finance_rag import FinanceRag

        options = {}
        if self.source:
            options["source"] = self.source
        if self.index:
            options["index"] = self.index
        return FinanceRag(demo=self.demo, **options)

    def _refresh_after_sync(self) -> str:
        """Rebuild the index after new rows land; report failure as text, not an exception."""
        try:
            if self._rag is None:
                self._rag = self._make_rag()
            stats = self._rag.refresh()
        except BaseException as exc:
            self._log(f"[{_now()}] 同步后重建索引失败:\n{traceback.format_exc()}")
            return f"数据已写入，但索引没有建成（{_friendly_error(exc)}），问答可能还看不到新内容。"
        return (f"索引已更新：{stats['articles']} 条记录、{stats['chunks']} 个分块，"
                f"最新同步日 {stats['dates'][-1]}。")

    @staticmethod
    def _describe_sync_error(exc: BaseException) -> str:
        from .jin10_ingest import SyncError

        if isinstance(exc, SyncError):
            return str(exc)
        return _friendly_error(exc)

    @staticmethod
    def _format_sync_report(report: dict, note: str) -> str:
        from .jin10_ingest import format_report

        return format_report(report, note)

    def _show_sync_status(self) -> None:
        from .credentials import status

        info = status()
        lines = [f"金十授权：{info['masked']}" if info["configured"] else "金十授权：未配置",
                 f"凭证位置：{info['source']}"]
        if info["configured"] and not info["valid"]:
            lines.append("提示：已保存的值格式不太像 Token，建议重新填写。")
        lines.extend(self._corpus_lines())
        self._add_message("bot", "\n".join(lines))

    def _corpus_lines(self) -> list[str]:
        import sqlite3

        from .config import SOURCE_DB

        target = self.source or SOURCE_DB
        if not target.is_file():
            return [f"本地库：{target}（尚未创建）"]
        try:
            with sqlite3.connect(target) as db:
                days = [row[0] for row in db.execute(
                    "SELECT DISTINCT market_date FROM articles ORDER BY market_date")]
        except sqlite3.Error as exc:
            return [f"本地库：{target}（读取失败：{type(exc).__name__}）"]
        if not days:
            return [f"本地库：{target}（暂无数据）"]
        return [f"本地库：{target}",
                f"已有数据：{len(days)} 天，{days[0]} 至 {days[-1]}（UTC+8）"]

    # ------------------------------------------------------------------
    # 金十授权引导
    # ------------------------------------------------------------------
    def _open_token_dialog(self, first_run: bool = False, reason: str | None = None) -> None:
        from .credentials import looks_valid, save_token, status

        if self._token_win is not None and self._token_win.winfo_exists():
            self._token_win.deiconify()
            self._token_win.lift()
            self._token_win.focus_force()
            return

        win = tk.Toplevel(self.root)
        self._token_win = win
        win.title("金十数据授权")
        win.configure(bg=Theme.COMPOSER_BG)
        win.transient(self.root)
        win.resizable(False, False)

        pad = self._s(18)
        body = tk.Frame(win, bg=Theme.COMPOSER_BG)
        body.pack(fill="both", expand=True, padx=pad, pady=pad)
        wrap = self._s(400)

        tk.Label(body, text="接入金十数据", font=self.f_title, bg=Theme.COMPOSER_BG,
                 fg=Theme.TITLE_FG, anchor="w").pack(fill="x")
        tk.Label(body,
                 text=reason or "配置金十 MCP Token 后，程序会自动同步最近 7 天的快讯并建立索引。",
                 font=self.f_sub, bg=Theme.COMPOSER_BG, fg=Theme.SUB_FG,
                 justify="left", wraplength=wrap, anchor="w").pack(fill="x",
                                                                  pady=(self._s(6), self._s(12)))
        link = tk.Label(body, text="① 打开 mcp.jin10.com/app ，登录后点「激活」复制 Token",
                        font=self.f_sub, bg=Theme.COMPOSER_BG, fg=Theme.LINK_FG,
                        cursor="hand2", anchor="w")
        link.pack(fill="x")
        link.bind("<Button-1>", lambda e: webbrowser.open("https://mcp.jin10.com/app"))
        tk.Label(body, text="② 粘贴到下面；③ 点「测试并保存」，通过后立即同步",
                 font=self.f_sub, bg=Theme.COMPOSER_BG, fg=Theme.SUB_FG,
                 justify="left", anchor="w").pack(fill="x", pady=(self._s(4), 0))

        row = tk.Frame(body, bg=Theme.COMPOSER_BG)
        row.pack(fill="x", pady=(self._s(12), 0))
        entry = tk.Entry(row, font=self.f_input, show="•", bd=0, highlightthickness=1,
                         highlightbackground=Theme.HEADER_LINE, highlightcolor=Theme.BTN_BG,
                         bg=Theme.FIELD_BG, fg=Theme.FIELD_FG,
                         insertbackground=Theme.FIELD_FG, width=32)
        entry.pack(side="left", fill="x", expand=True, ipady=self._s(6), ipadx=self._s(6))
        peek = tk.Label(row, text="显示", font=self.f_sub, bg=Theme.COMPOSER_BG,
                        fg=Theme.LINK_FG, cursor="hand2", padx=self._s(8))
        peek.pack(side="right")

        def toggle() -> None:
            entry.configure(show="" if entry.cget("show") else "•")
            peek.configure(text="隐藏" if not entry.cget("show") else "显示")

        peek.bind("<Button-1>", lambda e: toggle())

        current = status()
        hint = tk.Label(body, text=(f"当前已保存：{current['masked']}" if current["configured"]
                                    else "尚未保存任何 Token"),
                        font=self.f_sub, bg=Theme.COMPOSER_BG, fg=Theme.SUB_FG,
                        justify="left", wraplength=wrap, anchor="w")
        hint.pack(fill="x", pady=(self._s(8), 0))

        actions = tk.Frame(body, bg=Theme.COMPOSER_BG)
        actions.pack(fill="x", pady=(self._s(14), 0))

        submit = tk.Button(actions, text="测试并保存", font=self.f_sub, bg=Theme.BTN_BG,
                           fg=Theme.BTN_FG, activebackground=Theme.BTN_HOVER,
                           activeforeground=Theme.BTN_FG, bd=0, relief="flat",
                           padx=self._s(14), pady=self._s(6), cursor="hand2",
                           command=lambda: start())
        submit.pack(side="right")
        tk.Button(actions, text="稍后再说", font=self.f_sub, bg=Theme.COMPOSER_BG,
                  fg=Theme.SUB_FG, activebackground=Theme.COMPOSER_BG,
                  activeforeground=Theme.TITLE_FG, bd=0, relief="flat",
                  padx=self._s(10), pady=self._s(6), cursor="hand2",
                  command=lambda: self._close_token_dialog()).pack(side="right")

        def start() -> None:
            if submit.cget("state") == "disabled":
                return
            token = entry.get().strip()
            if not looks_valid(token):
                hint.configure(text="这看起来不像 Token：应当是 sk- 开头的一长串、不含空格。",
                               fg=Theme.DANGER_FG)
                return
            submit.configure(state="disabled", text="正在验证…")
            hint.configure(text="正在握手并读取首屏数据，请稍候…", fg=Theme.SUB_FG)

            def failed(exc: BaseException) -> None:
                submit.configure(state="normal", text="测试并保存")
                hint.configure(text="验证失败：" + self._describe_sync_error(exc),
                               fg=Theme.DANGER_FG)

            def succeeded(report: str) -> None:
                try:
                    save_token(token)
                except (OSError, ValueError) as exc:
                    failed(exc)
                    return
                self._log(f"[{_now()}] 金十授权已保存")
                hint.configure(text=report + "，授权已保存。", fg=Theme.ONLINE_DOT)
                submit.configure(state="normal", text="完成")
                self.root.after(700, self._close_token_dialog)
                self.root.after(900, self._auto_sync_after_auth)

            threading.Thread(target=self._validate_token, args=(token, succeeded, failed), daemon=True).start()

        entry.focus_set()
        win.bind("<Return>", lambda e: start())
        win.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + self._s(80)
        win.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _validate_token(self, token, succeeded, failed) -> None:
        from .jin10_ingest import verify_token

        try:
            report = verify_token(token)
        except Exception as exc:
            message = self._describe_sync_error(exc)
            self._log(f"[{_now()}] 授权验证失败：{message}")
            self.root.after(0, failed, exc)
        else:
            self.root.after(0, succeeded, report)

    def _close_token_dialog(self) -> None:
        if self._token_win is not None and self._token_win.winfo_exists():
            self._token_win.destroy()
        self._token_win = None

    def _auto_sync_after_auth(self) -> None:
        """授权刚完成：立刻把最近 7 天拉下来，这正是引导的终点。"""
        from .config import AUTO_SYNC_DAYS

        days = self._pending_days or AUTO_SYNC_DAYS or 7
        self._pending_days = None
        if not self.demo:
            self._start_sync(days)

    # ------------------------------------------------------------------
    # 聊天记录区
    # ------------------------------------------------------------------
    def _build_chat(self) -> None:
        wrap = tk.Frame(self.root, bg=Theme.CHAT_BG)
        wrap.pack(side="top", fill="both", expand=True)

        # 细滚动条（clam 主题下可以把箭头藏掉，接近企业微信那种极简滚动条）
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Chat.Vertical.TScrollbar",
            gripcount=0, width=self._s(8), arrowsize=self._s(8),
            background="#C9C9C9", darkcolor=Theme.CHAT_BG, lightcolor=Theme.CHAT_BG,
            troughcolor=Theme.CHAT_BG, bordercolor=Theme.CHAT_BG, arrowcolor="#B0B0B0",
            relief="flat",
        )
        style.map("Chat.Vertical.TScrollbar", background=[("active", "#ABABAB")])

        self.sb = ttk.Scrollbar(wrap, orient="vertical", style="Chat.Vertical.TScrollbar")
        self.sb.pack(side="right", fill="y")

        self.canvas = tk.Canvas(wrap, bg=Theme.CHAT_BG, highlightthickness=0,
                                bd=0, yscrollcommand=self.sb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.sb.configure(command=self.canvas.yview)

        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._on_wheel))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

    def _on_wheel(self, event) -> None:
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def _on_canvas_configure(self, event) -> None:
        # 宽度变了就得重排（气泡换行位置跟着变）；只有真的变了才重绘，免得死循环
        if abs(event.width - self._last_canvas_w) > 1:
            self._last_canvas_w = event.width
            self._render(scroll_to_end=False)

    # ------------------------------------------------------------------
    # 底部输入栏（仿企业微信）
    # ------------------------------------------------------------------
    def _build_composer(self) -> None:
        self.composer = tk.Frame(self.root, bg=Theme.COMPOSER_BG)
        self.composer.pack(side="bottom", fill="x")
        tk.Frame(self.composer, height=1, bg=Theme.HEADER_LINE).pack(fill="x")

        row = tk.Frame(self.composer, bg=Theme.COMPOSER_BG)
        row.pack(fill="x", padx=self._s(12), pady=self._s(10))
        self._composer_row = row

        # ---- 圆角输入框 ----
        self.field_canvas = tk.Canvas(row, bg=Theme.COMPOSER_BG, highlightthickness=0, bd=0)
        self.field_canvas.pack(side="left", fill="x", expand=True)
        self.field_canvas.bind("<Configure>", self._on_field_configure)
        self.field_canvas.bind("<Button-1>", lambda e: self.text.focus_set())

        self.text = tk.Text(
            self.field_canvas, wrap="word", bd=0, highlightthickness=0,
            bg=Theme.FIELD_BG, fg=Theme.FIELD_FG, font=self.f_input,
            insertbackground=Theme.FIELD_FG, relief="flat",
            padx=0, pady=0, undo=True, maxundo=-1,
        )
        self._text_win = self.field_canvas.create_window(
            self.FIELD_PAD_X, self.FIELD_PAD_Y, window=self.text,
            anchor="nw", width=self._s(10), height=self.LINE_H,
        )
        self.text.bind("<Return>", self._on_return)
        self.text.bind("<KeyRelease>", lambda e: self._autosize_field())
        self.text.bind("<FocusIn>", self._hide_placeholder)
        self.text.bind("<FocusOut>", self._on_focus_out)

        # ---- 发送按钮 ----
        self.btn_canvas = tk.Canvas(row, bg=Theme.COMPOSER_BG, highlightthickness=0, bd=0,
                                    width=self.BTN_W, height=self.BTN_H)
        self.btn_canvas.pack(side="right", padx=(self._s(10), 0), anchor="s")
        self._draw_send_button(Theme.BTN_BG)

        self._autosize_field()

    def _draw_send_button(self, color: str) -> None:
        self.btn_canvas.delete("all")
        w, h = self.BTN_W, self.BTN_H
        self._round_rect(self.btn_canvas, 1, 1, w - 1, h - 1, self._s(8), color, color)
        self.btn_canvas.create_text(w / 2, h / 2, text="发送", font=self.f_btn, fill=Theme.BTN_FG)
        self.btn_canvas.configure(cursor="hand2")
        self.btn_canvas.bind("<Button-1>", self._on_send_btn)
        self.btn_canvas.bind("<ButtonRelease-1>", self._on_send_release)
        self.btn_canvas.bind("<Enter>", self._on_btn_enter)
        self.btn_canvas.bind("<Leave>", self._on_btn_leave)

    def _on_btn_enter(self, _e) -> None:
        self._btn_state = "hover"
        self._draw_send_button(Theme.BTN_HOVER)

    def _on_btn_leave(self, _e) -> None:
        self._btn_state = "normal"
        self._draw_send_button(Theme.BTN_BG)

    def _on_send_btn(self, _e) -> None:
        self._btn_state = "down"
        self._draw_send_button(Theme.BTN_DOWN)

    def _on_send_release(self, _e) -> None:
        self._btn_state = "hover"
        self._draw_send_button(Theme.BTN_HOVER)
        self._send()

    def _on_field_configure(self, event) -> None:
        # Canvas 尺寸变了：重画圆角底 + 让内嵌 Text 跟着变宽
        w, h = event.width, event.height
        self.field_canvas.delete("bg")
        self._round_rect(self.field_canvas, 0, 0, w, h, self.RADIUS,
                         Theme.FIELD_BG, Theme.FIELD_BG, tags="bg")
        self.field_canvas.tag_lower("bg")
        inner_w = max(self._s(10), w - 2 * self.FIELD_PAD_X)
        self.field_canvas.itemconfigure(self._text_win, width=inner_w, height=max(1, h - 2 * self.FIELD_PAD_Y))

    def _autosize_field(self) -> None:
        """输入框随内容长高，1~5 行。"""
        if self._in_resize:
            return
        self._in_resize = True
        try:
            self.text.update_idletasks()
            try:
                n = int(self.text.count("1.0", "end-1c", "displaylines"))
            except Exception:
                n = 1
            n = max(1, min(n, 5))
            h = n * self.LINE_H + 2 * self.FIELD_PAD_Y
            if h != self._field_h:
                self._field_h = h
                self.field_canvas.configure(height=h)
        finally:
            self._in_resize = False

    def _on_return(self, event):
        # Shift+Enter 换行，Enter 直接发送
        if event.state & 0x0001:
            return None
        self._send()
        return "break"

    # ------------------------------------------------------------------
    # 输入框 placeholder
    # ------------------------------------------------------------------
    def _show_placeholder(self) -> None:
        if self.text.get("1.0", "end-1c").strip():
            return
        self._placeholder_on = True
        self.text.configure(fg=Theme.PLACEHOLDER)
        self.text.insert("1.0", "请输入您的问题…")
        self._autosize_field()

    def _hide_placeholder(self, _e=None) -> None:
        if self._placeholder_on:
            self._placeholder_on = False
            self.text.delete("1.0", "end")
            self.text.configure(fg=Theme.FIELD_FG)
            self._autosize_field()

    def _on_focus_out(self, _e=None) -> None:
        self._show_placeholder()

    def _read_input(self) -> str:
        if self._placeholder_on:
            return ""
        return self.text.get("1.0", "end-1c").strip()

    def _clear_input(self) -> None:
        self._placeholder_on = False
        self.text.delete("1.0", "end")
        self.text.configure(fg=Theme.FIELD_FG)
        self._autosize_field()

    # ------------------------------------------------------------------
    # 发送 / 收答案
    # ------------------------------------------------------------------
    def _send(self) -> None:
        from .finance_rag import MAX_QUESTION_CHARS, QUESTION_TOO_LONG

        question = self._read_input()
        if not question:
            return
        if len(question) > MAX_QUESTION_CHARS:
            self._add_message("bot", QUESTION_TOO_LONG, kind="error")
            return
        self._clear_input()
        self._add_message("user", question)

        tid = self._next_tid
        self._next_tid += 1
        self.typing_msgs[tid] = self._add_message("bot", "正在输入…", kind="typing")
        self.task_q.put(("ask", (tid, question)))

    def _add_message(self, role: str, text: str, kind: str = "normal") -> int:
        self.messages.append({"role": role, "text": text, "kind": kind})
        self._render(scroll_to_end=True)
        return len(self.messages) - 1

    def _poll_ui(self) -> None:
        try:
            while True:
                kind, tid, payload = self.ui_q.get_nowait()
                if kind == "ready":
                    self._set_status("在线", online=True)
                elif kind == "answer":
                    self._resolve(tid, payload, error=False)
                elif kind == "retrieved":
                    idx = self.typing_msgs.get(tid)
                    if idx is not None:
                        self.messages[idx]["text"] = f"检索命中 {payload} 条证据，正在核对…"
                        self._render(scroll_to_end=True)
                        break  # 放回事件循环绘制命中状态，再处理可能已排队的答案。
                elif kind == "error":
                    self._resolve(tid, payload, error=True)
                elif kind == "init_error":
                    self._set_status("待准备", online=False)
                    self._add_message("bot", payload, kind="error")
                elif kind == "auth_required":
                    self._pending_days = tid
                    self._open_token_dialog(reason=payload)
                elif kind == "syncing":
                    self._set_status(f"正在同步 {payload} 天数据…", online=True)
                elif kind == "sync_done":
                    text, error = payload
                    self._finish_sync(tid, text, error)
                elif kind == "auto_sync_note":
                    self._add_message("bot", payload)
        except queue.Empty:
            pass
        self.root.after(60, self._poll_ui)

    def _resolve(self, tid: int, text: str, error: bool) -> None:
        idx = self.typing_msgs.pop(tid, None)
        if idx is None:
            return
        self.messages[idx] = {
            "role": "bot",
            "text": text,
            "kind": "error" if error else "normal",
        }
        self._render(scroll_to_end=True)

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------
    def _round_rect(self, canvas, x1, y1, x2, y2, r, fill, outline=None, tags=None):
        """用两个矩形 + 四个扇形拼一个圆角矩形，返回 item 列表。"""
        r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
        outline = outline or fill
        kw = {"fill": fill, "outline": outline}
        if tags:
            kw["tags"] = tags
        items = [
            canvas.create_rectangle(x1 + r, y1, x2 - r, y2, **kw),
            canvas.create_rectangle(x1, y1 + r, x2, y2 - r, **kw),
            canvas.create_arc(x1, y1, x1 + 2 * r, y1 + 2 * r, start=90, extent=90,
                              style="pieslice", **kw),
            canvas.create_arc(x2 - 2 * r, y1, x2, y1 + 2 * r, start=0, extent=90,
                              style="pieslice", **kw),
            canvas.create_arc(x1, y2 - 2 * r, x1 + 2 * r, y2, start=180, extent=90,
                              style="pieslice", **kw),
            canvas.create_arc(x2 - 2 * r, y2 - 2 * r, x2, y2, start=270, extent=90,
                              style="pieslice", **kw),
        ]
        return items

    def _draw_avatar(self, x: float, y: float, is_me: bool) -> None:
        size = self.AV
        bg = Theme.AVATAR_ME if is_me else Theme.AVATAR_BOT
        label = "我" if is_me else "AI"
        self.canvas.create_oval(x, y, x + size, y + size, fill=bg, outline=bg)
        self.canvas.create_text(x + size / 2, y + size / 2 + self._s(1),
                                text=label, font=self.f_avatar, fill=Theme.AVATAR_FG)

    def _draw_message(self, msg: dict, y: float, width: int) -> float:
        is_me = msg["role"] == "user"
        text = msg.get("text", "")

        if msg.get("kind") == "typing":
            fg, fill = Theme.TYPING_FG, Theme.BOT_BUBBLE
        elif msg.get("kind") == "error":
            fg, fill = Theme.ERROR_FG, Theme.BOT_BUBBLE
        else:
            fg, fill = (Theme.ME_FG, Theme.ME_BUBBLE) if is_me else (Theme.BOT_FG, Theme.BOT_BUBBLE)

        # 头像
        if is_me:
            self._draw_avatar(width - self.PAD - self.AV, y, True)
        else:
            self._draw_avatar(self.PAD, y, False)

        # 气泡可用宽度：两边各留出「头像 + 间距 + 边距」的镜像空间
        avail = width - 2 * self.PAD - 2 * self.AV - 2 * self.GAP
        max_bubble = max(self._s(90), min(width * 0.68, avail))
        inner_w = max(self._s(40), int(max_bubble - 2 * self.BPX))

        # 先临时建文字量尺寸，位置稍后再摆
        text_id = self.canvas.create_text(
            0, 0, text=text, font=self.f_msg, fill=fg, anchor="nw",
            width=inner_w, justify="left",
        )
        bx1, by1, bx2, by2 = self.canvas.bbox(text_id)
        tw, th = bx2 - bx1, by2 - by1

        bubble_w = tw + 2 * self.BPX
        bubble_h = th + 2 * self.BPY

        if is_me:
            right = width - self.PAD - self.AV - self.GAP
            left = right - bubble_w
        else:
            left = self.PAD + self.AV + self.GAP
            right = left + bubble_w

        self._round_rect(self.canvas, left, y, right, y + bubble_h,
                         self.RADIUS, fill, fill)
        self.canvas.coords(text_id, left + self.BPX, y + self.BPY)
        self.canvas.tag_raise(text_id)

        return y + max(bubble_h, self.AV) + self.MGAP

    def _render(self, scroll_to_end: bool = True) -> None:
        width = self.canvas.winfo_width()
        if width <= 1:                       # 还没布局好，等 Configure 再来
            width = self._s(500)
        self.canvas.delete("all")

        y = float(self._s(18))
        for msg in self.messages:
            y = self._draw_message(msg, y, width)

        self.canvas.configure(scrollregion=(0, 0, width, y + self._s(10)))
        if scroll_to_end:
            self.canvas.update_idletasks()
            self.canvas.yview_moveto(1.0)

    # ------------------------------------------------------------------
    # 后台线程：模型加载 / 建库 / 检索 / 生成，全部在这里
    # ------------------------------------------------------------------
    def _log(self, text: str) -> None:
        try:
            _LOG_STREAM.write(text if text.endswith("\n") else text + "\n")
            _LOG_STREAM.flush()
        except Exception:
            pass

    def _worker_loop(self) -> None:
        # ---- 阶段一：补数据 + 预热（加载嵌入模型 + 幂等建索引）----
        try:
            self._log(f"[{_now()}] 预热：检查本地数据并加载模型 ...")
            self._rag = self._make_rag()
            if not self.demo:
                self._maybe_auto_sync()
            stats = self._rag.refresh(force=self.force_reindex)
            self._log(f"[{_now()}] 预热完成：{stats['articles']} 条原始记录，"
                      f"{stats['chunks']} 个索引分块，最新同步日 {stats['dates'][-1]}")
            self.ui_q.put(("ready", None, None))
        except Exception as exc:
            self._log(f"[{_now()}] 预热失败:\n{traceback.format_exc()}")
            self.ui_q.put(("init_error", None, _friendly_error(exc)))

        # ---- 阶段二：串行处理同步与提问（避免同时抢模型和写库）----
        while True:
            kind, payload = self.task_q.get()
            if kind == "sync":
                days, idx = payload
                self._run_sync(days, idx)
                continue
            tid, question = payload
            retrieved = False

            def show_retrieval(count: int) -> None:
                nonlocal retrieved
                retrieved = True
                self.ui_q.put(("retrieved", tid, count))

            try:
                self._log(f"[{_now()}] 提问: {question}")
                from .finance_rag import format_answer

                if self._rag is None:
                    self._rag = self._make_rag()
                was_ready = bool(self._rag.days)
                result = self._rag.answer(question, on_retrieved=show_retrieval)
                if self._rag.days and not was_ready:
                    self.ui_q.put(("ready", None, None))
                if result["sources"] and not retrieved:
                    show_retrieval(len(result["sources"]))
                route = result.get("route", "unknown")
                detail = result["answer"].splitlines()[-1] if route == "refusal" else f"证据 {len(result['sources'])} 条"
                self._log(f"[{_now()}] {route} {detail}")
                self.ui_q.put(("answer", tid, format_answer(result, show_sources=True)))
            except BaseException as exc:
                # 详细堆栈只进日志
                self._log(f"[{_now()}] 回答失败:\n{traceback.format_exc()}")
                self.ui_q.put(("error", tid, _friendly_error(exc)))

    def _run_sync(self, days: int, idx: int) -> None:
        """后台线程里跑一次同步，再把结果作为一条机器人消息交回主线程。"""
        from .config import SOURCE_DB
        from .jin10_ingest import Jin10AuthError, sync

        try:
            target = self.source or SOURCE_DB
            report = sync(target, days=days)
            self._log(f"[{_now()}] 同步完成：{report}")
            note = self._refresh_after_sync()
            self.ui_q.put(("sync_done", idx, (self._format_sync_report(report, note), False)))
        except Jin10AuthError as exc:
            self.ui_q.put(("sync_done", idx, ("同步没有完成：" + str(exc), True)))
            self.ui_q.put(("auth_required", days, str(exc)))
        except Exception as exc:
            self._log(f"[{_now()}] 同步失败:\n{traceback.format_exc()}")
            self.ui_q.put(("sync_done", idx,
                           ("同步没有完成：" + self._describe_sync_error(exc), True)))

    # ------------------------------------------------------------------
    def _on_close(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


def _now() -> str:
    import datetime

    return datetime.datetime.now().strftime("%H:%M:%S")


def run(force_reindex: bool = False, source=None, index=None, demo: bool = False) -> None:
    """启动界面。命令行入口调用此函数。"""
    _enable_hidpi()
    app = ChatApp(start_backend=True, force_reindex=force_reindex,
                  source=source, index=index, demo=demo)
    app.run()


if __name__ == "__main__":
    from .config import DEMO_DB, DEMO_INDEX_DB

    demo_mode = "--demo" in sys.argv[1:]
    run(force_reindex="--reindex" in sys.argv[1:],
        source=DEMO_DB if demo_mode else None,
        index=DEMO_INDEX_DB if demo_mode else None,
        demo=demo_mode)
