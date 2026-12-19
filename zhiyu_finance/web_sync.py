"""One local workbench's Jin10 jobs. Only settings go to JSON, never tokens."""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import csv
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock, Thread, Timer, current_thread

from . import credentials, import_news, jin10_ingest
from .config import MARKET_TZ

INTERVALS = (15, 30, 60, 180)
WINDOWS = os.name == "nt"


class WebSyncError(Exception):
    """Only fixed, public messages may cross the HTTP boundary."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _token_source() -> str:
    if os.getenv("JIN10_MCP_TOKEN", "").strip():
        return "env"
    try:
        return "stored" if credentials.has_token() else "none"
    except OSError:
        return "none"


def _diagnosis(exc):
    for kind, message in (
        (jin10_ingest.PageLimitError, "已达分页安全上限，未完成扫描，本轮未提交。"),
        (jin10_ingest.Jin10ProxyError, "代理连接失败，请检查代理或切换直连。"),
        (jin10_ingest.Jin10ConnectError, "连接金十失败，请检查网络与连接方式。"),
        (jin10_ingest.Jin10ReadError, "金十响应超时或读取中断。"),
        (jin10_ingest.Jin10RateLimitError, "金十接口限流或额度不足，请稍后再试。"),
    ):
        if isinstance(exc, kind):
            return message
    return "金十接口未完成请求，请检查权限和数据范围。"


class WebSync:
    def __init__(self, source: Path):
        self.source = source.resolve()
        # Opting one corpus into scheduled writes must not enable them for another.
        key = sha256(os.path.normcase(str(self.source)).encode()).hexdigest()[:24]
        self._path = credentials.STATE_DIR / f"web-sync-{key}.json"
        self._lock = Lock()
        self._timer: Timer | None = None
        self._worker: Thread | None = None
        self._started = self._closed = self._verifying = False
        self._last_sync = self._retry_at = None
        self._direct = True
        self._message, self._result = "", "idle"
        self._auto, self._interval = False, 60
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if (type(data["auto"]) is bool and type(data["interval"]) is int
                    and data["interval"] in INTERVALS):
                self._auto, self._interval = data["auto"], data["interval"]
                self._direct = data.get("direct") is not False
        except (OSError, ValueError, TypeError, KeyError):
            pass  # First run or unreadable settings: never schedule writes by default.

    def start(self):
        with self._lock:
            if not self._started and not self._closed:
                self._started = True
                self._schedule_locked(immediate=True)

    def close(self):
        with self._lock:
            self._closed = True
            if self._timer:
                self._timer.cancel()
                self._timer = None

    def _schedule_locked(self, *, immediate=False, retry_days=None):
        self._retry_at = None
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if retry_days is not None and not self._closed and self._started:
            self._retry_at = (datetime.now(MARKET_TZ) + timedelta(seconds=60)).isoformat(timespec="seconds")
            self._timer = Timer(60, self._tick, args=(retry_days,))
            self._timer.daemon = True
            self._timer.start()
            return
        if (not self._started or self._closed or not self._auto or self._worker
                or self._verifying or _token_source() == "none"):
            return
        if immediate:
            self._launch_locked(None)
        else:
            self._timer = Timer(self._interval * 60, self._tick)
            self._timer.daemon = True
            self._timer.start()

    def _tick(self, retry_days=None):
        with self._lock:
            # Ignore a timer cancelled just as its callback began.
            if self._timer is current_thread():
                self._timer = None
                if retry_days is not None and not self._closed:
                    self._launch_locked(retry_days or None, retry=True)
                else:
                    self._schedule_locked(immediate=True)

    def _status_locked(self):
        source = _token_source()
        return dict(direct=self._direct, retry_at=self._retry_at,
                    configured=source != "none", token_source=source,
                    can_save=WINDOWS and source != "env", auto=self._auto,
                    interval=self._interval, running=self._worker is not None,
                    verifying=self._verifying, last_sync=self._last_sync,
                    message=self._message, result=self._result)

    def status(self):
        with self._lock:
            return self._status_locked()

    def _check_idle_locked(self):
        if self._closed:
            raise WebSyncError("服务正在关闭。", 503)
        if self._worker or self._verifying:
            raise WebSyncError("金十任务正在进行，请稍后重试。", 409)

    def configure(self, auto: bool, interval: int = 60, direct: bool | None = None) -> dict:
        if type(auto) is not bool or type(interval) is not int or interval not in INTERVALS:
            raise WebSyncError("请选择有效的自动同步间隔。")
        with self._lock:
            if self._closed:
                raise WebSyncError("服务正在关闭。", 503)
            if direct is None:
                direct = self._direct
            if type(direct) is not bool:
                raise WebSyncError("连接方式无效。")
            if direct != self._direct:
                self._check_idle_locked()
            if auto and _token_source() == "none":
                raise WebSyncError("请先配置金十 Token。")
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self._path.parent,
                                        delete_on_close=False) as f:
                    json.dump(dict(auto=auto, interval=interval, direct=direct), f)
                    f.close()
                    os.replace(f.name, self._path)
            except OSError:
                raise WebSyncError("无法保存自动同步设置。", 500) from None
            enabling = auto and not self._auto
            self._auto, self._interval, self._direct = auto, interval, direct
            self._schedule_locked(immediate=enabling)
            return self._status_locked()

    def save_token(self, token: str) -> dict:
        token = token.strip()
        if not credentials.looks_valid(token) or not token.isprintable() or len(token) > 4096:
            raise WebSyncError("请填写有效的金十 Token。")
        with self._lock:
            self._check_idle_locked()
            if not WINDOWS:
                raise WebSyncError("当前平台不支持 Windows 加密保存，请使用环境变量。", 403)
            if _token_source() == "env":
                raise WebSyncError("请在服务端更新环境变量中的金十 Token。", 409)
            self._verifying = True
            self._schedule_locked()
        saved = False
        try:
            try:
                jin10_ingest.verify_token(token, direct=self._direct)
            except jin10_ingest.Jin10AuthError:
                raise WebSyncError("金十 Token 无效或未授权。") from None
            except jin10_ingest.SyncError as exc:
                raise WebSyncError(_diagnosis(exc), 502) from None
            except Exception:
                raise WebSyncError("验证失败，请检查网络与金十接口权限。", 502) from None
            try:
                credentials.save_token(token)
                saved = True
            except Exception:
                raise WebSyncError("无法加密保存金十 Token。", 500) from None
        finally:
            with self._lock:
                self._verifying = False
                self._schedule_locked(immediate=saved)
        return self.status()

    def sync(self, days: int) -> dict:
        if type(days) is not int or days not in (1, 3, 7):
            raise WebSyncError("同步范围仅支持 1、3 或 7 天。")
        with self._lock:
            self._check_idle_locked()
            if _token_source() == "none":
                raise WebSyncError("请先配置金十 Token。")
            self._launch_locked(days)
            return self._status_locked()

    def import_history(self, kind: str, content: str):
        """Only a local file body is accepted. No server path or external URL."""
        with self._lock:
            self._check_idle_locked()
            self._worker = current_thread()
            self._schedule_locked()
        try:
            if len(content.encode("utf-8")) > import_news.LIMIT:
                raise WebSyncError("文件超过 16 MiB。", 413)
            with StringIO(content.removeprefix("\ufeff"), newline="") as stream:
                return import_news.merge_stream(stream, "." + kind, self.source)
        except (csv.Error, ValueError):
            raise WebSyncError("导入失败，请核对 CSV 或 JSONL 字段、编码和时区。") from None
        except WebSyncError:
            raise
        except Exception:
            raise WebSyncError("无法写入历史记录，请检查新闻库。", 500) from None
        finally:
            with self._lock:
                self._worker = None
                self._schedule_locked()

    def _launch_locked(self, days, retry=False):
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._retry_at = None
        self._worker = Thread(target=self._run, args=(days, retry, self._auto), daemon=True, name="jin10-web-sync")
        try:
            self._worker.start()
        except RuntimeError:
            self._worker = None
            raise WebSyncError("无法启动后台同步。", 503) from None

    def _run(self, days, retry, was_auto):
        retry_days = None
        try:
            report = jin10_ingest.sync(self.source, days=days, direct=self._direct)
            count = int(report["days_marked"])
            articles = int(report["articles"])
            if "joint_start" in report:
                result = "partial" if report["limited"] or not report["joint_start"] else "success"
                message = jin10_ingest.format_report(report)
            else:
                # Older embedded sync adapters return day counts only.
                result = "success" if days is None or count == days else "partial"
                message = f"本轮取回 {articles} 条，记录日期 {count}" + (f"/{days} 天。" if days else " 天。")
                if any(feed.get("stop") == "server_end" for feed in report.get("feeds", {}).values()):
                    result = "partial"
                    message += "金十已返回末页，最早一天可能只有部分数据。"
        except jin10_ingest.Jin10AuthError:
            result, message = "error", "金十授权失败，请检查 Token。"
        except jin10_ingest.SyncError as exc:
            result, message = "error", _diagnosis(exc)
            if not retry and isinstance(exc, (jin10_ingest.Jin10ConnectError, jin10_ingest.Jin10ReadError)):
                retry_days = days or 0  # 0 retries the automatic range, None disables the timer.
        except Exception:
            # Upstream exceptions and response bodies may contain credentials.
            result, message = "error", "同步失败，请检查网络、金十接口权限和新闻库写入权限。"
        with self._lock:
            self._worker = None
            self._last_sync = datetime.now(MARKET_TZ).isoformat(timespec="microseconds")
            self._result, self._message = result, message
            self._schedule_locked(retry_days=None if was_auto and not self._auto else retry_days)
