"""严格 Debug 模式与全链路结构化诊断日志系统。

特性：
- 双路滚动落盘：人类可读 `app.log` + 机器可检索 `events.jsonl`（线程安全、运行时热切级别/配额）。
- 强制脱敏过滤：全链路拦截 GitHub Token / Bearer / 代理凭据，导出诊断包可选自动掩码用户路径。
- 上下文关联：通过 `contextvars` 自动注入 HTTP `req_id` 与后台任务 `job_id`。
- 异常兜底：支持进程未捕获异常与子线程异常钩子。
- Bug 诊断包导出：一键生成脱敏 `.zip`（环境指纹 + 脱敏配置 + Markdown 报障模板 + 滚动日志）。
"""
from __future__ import annotations

import contextvars
import copy
import datetime as dt
import importlib.metadata
import io
import json
import logging
import logging.handlers
import os
import platform
import re
import sys
import threading
import traceback
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import __version__ as APP_VERSION
from .config import RUNTIME_DIR

DEFAULT_LOGS_DIR = RUNTIME_DIR / "logs"

REQUEST_ID_VAR: contextvars.ContextVar[str] = contextvars.ContextVar("cmm_req_id", default="")
JOB_ID_VAR: contextvars.ContextVar[str] = contextvars.ContextVar("cmm_job_id", default="")

_LOG_LOCK = threading.RLock()
_ACTIVE_SECRETS: set[str] = set()
_HOOKS_INSTALLED = False
_SESSION_ID = uuid.uuid4().hex[:10]
_STARTED_AT = dt.datetime.now().isoformat(timespec="seconds")
_STATE: dict[str, Any] = {
    "configured": False,
    "enabled": False,
    "log_level": "INFO",
    "effective_level": "INFO",
    "logs_dir": str(DEFAULT_LOGS_DIR),
    "max_file_mb": 5,
    "backup_count": 5,
    "log_http_requests": True,
    "log_frontend_events": True,
    "capture_console": False,
    "sanitize_exports": True,
}

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b"), "<REDACTED_GH_TOKEN>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"), "<REDACTED_GH_PAT>"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(Authorization[\"']?\s*[:=]\s*[\"']?(?:Bearer|Basic|token)\s+)[^\s\"',}]+"), r"\1<REDACTED>"),
    (re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@"), r"\1<REDACTED_CRED>@"),
)
_WIN_USER_PATH_RE = re.compile(r"([A-Za-z]:[\\/]+Users[\\/]+)([^\\/\s\"',;]+)", re.IGNORECASE)


def get_logger(name: str) -> logging.Logger:
    """获取归属在 `cmm.*` 命名空间下的模块日志器。"""
    clean = (name or "core").strip()
    if clean == "cmm" or clean.startswith("cmm."):
        return logging.getLogger(clean)
    return logging.getLogger(f"cmm.{clean}")


@contextmanager
def bind_request_id(req_id: str) -> Iterator[None]:
    tok = REQUEST_ID_VAR.set(req_id)
    try:
        yield
    finally:
        REQUEST_ID_VAR.reset(tok)


@contextmanager
def bind_job_id(job_id: str) -> Iterator[None]:
    tok = JOB_ID_VAR.set(job_id)
    try:
        yield
    finally:
        JOB_ID_VAR.reset(tok)


def sanitize_text(text: str, *, mask_user_paths: bool = False) -> str:
    """脱敏日志文本中的令牌、凭据及可选的本机用户名路径。"""
    if not text:
        return ""
    out = str(text)
    with _LOG_LOCK:
        secrets_snapshot = list(_ACTIVE_SECRETS)
    for sec in secrets_snapshot:
        if sec and len(sec) >= 6 and sec in out:
            out = out.replace(sec, "<REDACTED_SECRET>")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    if mask_user_paths:
        home_str = str(Path.home())
        if home_str:
            out = out.replace(home_str, r"C:\Users\<USER>")
            out = out.replace(home_str.replace("\\", "/"), "C:/Users/<USER>")
        out = _WIN_USER_PATH_RE.sub(r"\1<USER>", out)
    return out


def sanitize_obj(obj: Any, *, mask_user_paths: bool = False) -> Any:
    """递归脱敏任意 JSON 可序列化对象。"""
    if isinstance(obj, str):
        return sanitize_text(obj, mask_user_paths=mask_user_paths)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(tok in kl for tok in ("token", "password", "secret", "authorization", "api_key", "cookie")):
                out[k] = "<REDACTED>" if v else ""
            else:
                out[k] = sanitize_obj(v, mask_user_paths=mask_user_paths)
        return out
    if isinstance(obj, list):
        return [sanitize_obj(x, mask_user_paths=mask_user_paths) for x in obj]
    if isinstance(obj, tuple):
        return [sanitize_obj(x, mask_user_paths=mask_user_paths) for x in obj]
    return obj


class _ContextAndRedactFilter(logging.Filter):
    """自动注入 req_id / job_id 并强制脱敏消息与 extra 字段。"""

    def filter(self, record: logging.LogRecord) -> bool:
        req_id = getattr(record, "req_id", "") or REQUEST_ID_VAR.get("")
        job_id = getattr(record, "job_id", "") or JOB_ID_VAR.get("")
        record.req_id = req_id
        record.job_id = job_id
        if not getattr(record, "_cmm_sanitized", False):
            record._cmm_clean_msg = sanitize_text(record.getMessage(), mask_user_paths=False)
            extra_data = getattr(record, "cmm_extra", None)
            if extra_data is not None:
                try:
                    record.cmm_extra = sanitize_obj(extra_data, mask_user_paths=False)
                except Exception:
                    record.cmm_extra = {"_error": "extra_sanitize_failed"}
            record._cmm_sanitized = True
        return True


class _HumanFormatter(logging.Formatter):
    """易读单行文本日志格式（供 app.log 与人工排错）。"""

    def format(self, record: logging.LogRecord) -> str:
        ts = dt.datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        msg = getattr(record, "_cmm_clean_msg", None)
        if msg is None:
            msg = sanitize_text(record.getMessage(), mask_user_paths=False)
        tags: list[str] = []
        req_id = getattr(record, "req_id", "")
        job_id = getattr(record, "job_id", "")
        if req_id:
            tags.append(f"req={req_id}")
        if job_id:
            tags.append(f"job={job_id}")
        tag_str = f" [{' '.join(tags)}]" if tags else ""
        extra = getattr(record, "cmm_extra", None)
        extra_str = ""
        if extra:
            try:
                extra_str = " | " + json.dumps(extra, ensure_ascii=False, default=str)
            except Exception:
                extra_str = f" | {extra}"
        line = f"{ts} | {record.levelname:<7} | {record.name:<18}{tag_str} | {msg}{extra_str}"
        if record.exc_info:
            exc_text = getattr(record, "_cmm_clean_exc", None)
            if exc_text is None:
                exc_text = sanitize_text(self.formatException(record.exc_info), mask_user_paths=False)
                record._cmm_clean_exc = exc_text
            line += "\n" + exc_text
        return line


class _JsonlFormatter(logging.Formatter):
    """严格结构化 JSONL 格式（供前端诊断面板检索与自动分析）。"""

    def format(self, record: logging.LogRecord) -> str:
        ts = dt.datetime.fromtimestamp(record.created).isoformat(timespec="milliseconds")
        msg = getattr(record, "_cmm_clean_msg", None)
        if msg is None:
            msg = sanitize_text(record.getMessage(), mask_user_paths=False)
        exc_text = ""
        if record.exc_info:
            exc_text = getattr(record, "_cmm_clean_exc", None) or ""
            if not exc_text:
                exc_text = sanitize_text(self.formatException(record.exc_info), mask_user_paths=False)
                record._cmm_clean_exc = exc_text
        payload: dict[str, Any] = {
            "ts": ts,
            "level": record.levelname,
            "logger": record.name,
            "req_id": getattr(record, "req_id", ""),
            "job_id": getattr(record, "job_id", ""),
            "thread": record.threadName,
            "msg": msg,
        }
        extra = getattr(record, "cmm_extra", None)
        if extra:
            payload["extra"] = extra
        if exc_text:
            payload["exc"] = exc_text
        return json.dumps(payload, ensure_ascii=False, default=str)


def log_event(
    logger_name: str,
    level: int,
    msg: str,
    *,
    extra: dict[str, Any] | None = None,
    exc_info: Any = None,
) -> None:
    """便捷写入结构化事件日志（自动绑定 extra、req_id、job_id 与脱敏）。"""
    lg = get_logger(logger_name)
    if not lg.isEnabledFor(level):
        return
    lg.log(level, msg, extra={"cmm_extra": extra} if extra is not None else None, exc_info=exc_info)


def configure_logging(cfg: dict[str, Any] | None = None, *, logs_dir: Path | None = None) -> dict[str, Any]:
    """根据配置初始化或热更新全局滚动日志系统。"""
    cfg_dict = cfg if isinstance(cfg, dict) else {}
    d_cfg = cfg_dict.get("debug") if isinstance(cfg_dict.get("debug"), dict) else {}
    p_cfg = cfg_dict.get("plugins") if isinstance(cfg_dict.get("plugins"), dict) else {}

    enabled = bool(d_cfg.get("enabled", False))
    raw_level = str(d_cfg.get("log_level") or "INFO").strip().upper()
    if raw_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raw_level = "INFO"
    eff_level_name = "DEBUG" if enabled else raw_level
    eff_level = getattr(logging, eff_level_name, logging.INFO)

    try:
        max_mb = min(50, max(1, int(d_cfg.get("max_file_mb", 5))))
    except (TypeError, ValueError):
        max_mb = 5
    try:
        backup_cnt = min(20, max(1, int(d_cfg.get("backup_count", 5))))
    except (TypeError, ValueError):
        backup_cnt = 5

    target_dir = Path(logs_dir) if logs_dir else DEFAULT_LOGS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    app_log_path = target_dir / "app.log"
    events_log_path = target_dir / "events.jsonl"

    with _LOG_LOCK:
        _ACTIVE_SECRETS.clear()
        gh_tok = str(p_cfg.get("github_token") or "").strip()
        if gh_tok:
            _ACTIVE_SECRETS.add(gh_tok)

        root_lg = logging.getLogger("cmm")
        root_lg.setLevel(eff_level)
        root_lg.propagate = False

        # 若目录或滚动参数变更，重建双路 RotatingFileHandler
        need_rebuild = (
            not _STATE["configured"]
            or _STATE["logs_dir"] != str(target_dir)
            or _STATE["max_file_mb"] != max_mb
            or _STATE["backup_count"] != backup_cnt
            or len(root_lg.handlers) < 2
        )

        if need_rebuild:
            for h in list(root_lg.handlers):
                root_lg.removeHandler(h)
                try:
                    h.close()
                except Exception:
                    pass

            max_bytes = max_mb * 1024 * 1024
            flt = _ContextAndRedactFilter()

            h_text = logging.handlers.RotatingFileHandler(
                str(app_log_path),
                maxBytes=max_bytes,
                backupCount=backup_cnt,
                encoding="utf-8",
            )
            h_text.setLevel(eff_level)
            h_text.setFormatter(_HumanFormatter())
            h_text.addFilter(flt)

            h_json = logging.handlers.RotatingFileHandler(
                str(events_log_path),
                maxBytes=max_bytes,
                backupCount=backup_cnt,
                encoding="utf-8",
            )
            h_json.setLevel(eff_level)
            h_json.setFormatter(_JsonlFormatter())
            h_json.addFilter(flt)

            root_lg.addHandler(h_text)
            root_lg.addHandler(h_json)
        else:
            for h in root_lg.handlers:
                h.setLevel(eff_level)

        prev_enabled = _STATE["enabled"]
        prev_level = _STATE["effective_level"]
        was_configured = _STATE["configured"]
        _STATE.update({
            "configured": True,
            "enabled": enabled,
            "log_level": raw_level,
            "effective_level": eff_level_name,
            "logs_dir": str(target_dir),
            "max_file_mb": max_mb,
            "backup_count": backup_cnt,
            "log_http_requests": bool(d_cfg.get("log_http_requests", True)),
            "log_frontend_events": bool(d_cfg.get("log_frontend_events", True)),
            "capture_console": bool(d_cfg.get("capture_console", False)),
            "sanitize_exports": bool(d_cfg.get("sanitize_exports", True)),
        })

    if not was_configured:
        log_event(
            "diagnostics",
            logging.INFO,
            "诊断日志系统已启动",
            extra={
                "session_id": _SESSION_ID,
                "version": APP_VERSION,
                "debug_enabled": enabled,
                "effective_level": eff_level_name,
                "max_file_mb": max_mb,
                "backup_count": backup_cnt,
            },
        )
    elif prev_enabled != enabled or prev_level != eff_level_name:
        log_event(
            "diagnostics",
            logging.INFO,
            f"诊断日志配置已热更新（Debug={'开启' if enabled else '关闭'}，级别={eff_level_name}）",
            extra={
                "debug_enabled": enabled,
                "effective_level": eff_level_name,
                "max_file_mb": max_mb,
                "backup_count": backup_cnt,
            },
        )

    return get_diagnostics_status()


def get_diagnostics_status(logs_dir: Path | None = None) -> dict[str, Any]:
    """返回当前诊断模式与日志文件占用概况。"""
    with _LOG_LOCK:
        st = dict(_STATE)
    ldir = Path(logs_dir) if logs_dir else Path(st["logs_dir"])
    app_log = ldir / "app.log"
    events_log = ldir / "events.jsonl"
    app_bytes = app_log.stat().st_size if app_log.is_file() else 0
    events_bytes = events_log.stat().st_size if events_log.is_file() else 0
    total_bytes = 0
    file_count = 0
    if ldir.is_dir():
        for p in ldir.iterdir():
            if p.is_file() and (p.name.startswith("app.log") or p.name.startswith("events.jsonl")):
                try:
                    total_bytes += p.stat().st_size
                    file_count += 1
                except OSError:
                    pass
    return {
        **st,
        "logs_dir": str(ldir),
        "session_id": _SESSION_ID,
        "started_at": _STARTED_AT,
        "version": APP_VERSION,
        "app_log_bytes": app_bytes,
        "events_log_bytes": events_bytes,
        "total_log_bytes": total_bytes,
        "log_file_count": file_count,
    }


def install_exception_hooks() -> None:
    """安装进程主线程与后台线程未捕获异常钩子，确保崩溃堆栈落盘。"""
    global _HOOKS_INSTALLED
    with _LOG_LOCK:
        if _HOOKS_INSTALLED:
            return
        _HOOKS_INSTALLED = True

    orig_sys_hook = sys.excepthook
    orig_thread_hook = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        try:
            get_logger("crash").critical(
                "未捕获主线程异常",
                exc_info=(exc_type, exc_value, exc_tb),
            )
        except Exception:
            pass
        orig_sys_hook(exc_type, exc_value, exc_tb)

    def _thread_hook(args: Any) -> None:
        try:
            tname = getattr(getattr(args, "thread", None), "name", "unknown")
            get_logger("crash").critical(
                f"未捕获后台线程异常（thread={tname}）",
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
        except Exception:
            pass
        if callable(orig_thread_hook):
            orig_thread_hook(args)

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook


def record_frontend_events(events: list[dict[str, Any]], cfg: dict[str, Any] | None = None) -> int:
    """接收前端批量上报的错误/告警/调试轨迹并写入 `cmm.frontend`。"""
    d_cfg = (cfg or {}).get("debug") or {}
    if not d_cfg.get("log_frontend_events", True):
        return 0
    debug_on = bool(d_cfg.get("enabled", False))
    level_map = {
        "debug": logging.DEBUG,
        "info": logging.INFO,
        "warn": logging.WARNING,
        "warning": logging.WARNING,
        "error": logging.ERROR,
    }
    accepted = 0
    for raw in (events or [])[:50]:
        if not isinstance(raw, dict):
            continue
        lvl_str = str(raw.get("level") or "info").strip().lower()
        lvl = level_map.get(lvl_str, logging.INFO)
        # 未开启严格 Debug 模式时，仅保留前端 WARNING/ERROR，避免把日常交互写爆日志
        if not debug_on and lvl < logging.WARNING:
            continue
        msg = str(raw.get("message") or raw.get("msg") or "").strip()[:2000]
        if not msg:
            continue
        extra: dict[str, Any] = {}
        for k in ("kind", "view", "url", "status", "source", "line", "col", "client_ts"):
            if raw.get(k) not in (None, ""):
                extra[k] = str(raw[k])[:500]
        if raw.get("stack"):
            extra["stack"] = str(raw["stack"])[:4000]
        if isinstance(raw.get("detail"), dict):
            extra["detail"] = raw["detail"]
        log_event("frontend", lvl, msg, extra=extra or None)
        accepted += 1
    return accepted


def read_log_events(
    *,
    logs_dir: Path | None = None,
    level: str = "",
    logger_filter: str = "",
    q: str = "",
    limit: int = 200,
) -> dict[str, Any]:
    """倒序读取最近的 JSONL 结构化日志，支持级别、模块与关键字过滤。"""
    st = get_diagnostics_status(logs_dir)
    ldir = Path(st["logs_dir"])
    events_file = ldir / "events.jsonl"
    lim = min(1000, max(10, int(limit or 200)))
    lvl_filter = (level or "").strip().upper()
    lg_filter = (logger_filter or "").strip().lower()
    q_low = (q or "").strip().lower()

    entries: list[dict[str, Any]] = []
    error_count = 0
    warn_count = 0

    if events_file.is_file():
        try:
            max_tail = 2 * 1024 * 1024
            fsize = events_file.stat().st_size
            with events_file.open("rb") as fh:
                if fsize > max_tail:
                    fh.seek(fsize - max_tail)
                    fh.readline()  # 丢弃截断首行
                raw_lines = fh.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            raw_lines = []
        for line in reversed(raw_lines):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            it_lvl = str(item.get("level") or "").upper()
            if it_lvl in ("ERROR", "CRITICAL"):
                error_count += 1
            elif it_lvl == "WARNING":
                warn_count += 1
            if lvl_filter and lvl_filter != "ALL":
                if lvl_filter == "ERROR":
                    if it_lvl not in ("ERROR", "CRITICAL"):
                        continue
                elif it_lvl != lvl_filter:
                    continue
            if lg_filter and lg_filter not in str(item.get("logger") or "").lower():
                continue
            if q_low:
                hay = " ".join([
                    str(item.get("msg") or ""),
                    str(item.get("logger") or ""),
                    str(item.get("req_id") or ""),
                    str(item.get("job_id") or ""),
                    str(item.get("exc") or ""),
                    json.dumps(item.get("extra") or {}, ensure_ascii=False, default=str),
                ]).lower()
                if q_low not in hay:
                    continue
            entries.append(item)
            if len(entries) >= lim:
                break

    return {
        "status": st,
        "entries": entries,
        "counts": {
            "returned": len(entries),
            "errors_in_current_file": error_count,
            "warnings_in_current_file": warn_count,
        },
    }


def clear_logs(cfg: dict[str, Any] | None = None, *, logs_dir: Path | None = None) -> dict[str, Any]:
    """安全清空当前与滚动归档日志，并重建句柄。"""
    with _LOG_LOCK:
        ldir = Path(logs_dir) if logs_dir else Path(_STATE["logs_dir"])
        root_lg = logging.getLogger("cmm")
        for h in list(root_lg.handlers):
            root_lg.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass
        removed = 0
        if ldir.is_dir():
            for p in ldir.iterdir():
                if p.is_file() and (p.name.startswith("app.log") or p.name.startswith("events.jsonl")):
                    try:
                        p.unlink()
                        removed += 1
                    except OSError:
                        pass
        _STATE["configured"] = False
    st = configure_logging(cfg, logs_dir=ldir)
    log_event("diagnostics", logging.INFO, f"用户已清空日志文件（移除 {removed} 个文件）")
    return {"ok": True, "removed_files": removed, "status": st}


def _pkg_version(pkg: str) -> str:
    try:
        return importlib.metadata.version(pkg)
    except Exception:
        return "not_installed"


def build_bug_report_markdown(
    cfg: dict[str, Any],
    *,
    stats: dict[str, Any] | None = None,
    logs_dir: Path | None = None,
) -> str:
    """生成可直接粘贴至 GitHub Issue 的脱敏 Markdown 报障摘要。"""
    st = get_diagnostics_status(logs_dir)
    d_cfg = (cfg or {}).get("debug") or {}
    mask = bool(d_cfg.get("sanitize_exports", True))
    err_data = read_log_events(logs_dir=Path(st["logs_dir"]), level="ERROR", limit=10)
    recent_errs = err_data["entries"]

    lines = [
        "### 运行环境",
        f"- **工具版本**: `v{APP_VERSION}` (session `{st['session_id']}`)",
        f"- **操作系统**: `{platform.system()} {platform.release()} ({platform.version()})` · `{platform.machine()}`",
        f"- **Python**: `{platform.python_version()}`",
        f"- **关键依赖**: `fastapi={_pkg_version('fastapi')}`, `uvicorn={_pkg_version('uvicorn')}`, `pywebview={_pkg_version('pywebview')}`",
        f"- **Debug 模式**: `{'开启' if st['enabled'] else '关闭'}`（有效级别 `{st['effective_level']}`）",
    ]
    if stats:
        lines.append(
            f"- **本地库规模**: `{stats.get('mods_total', 0)}` Mod · `{stats.get('chara_f', 0) + stats.get('chara_m', 0)}` 角色卡 · `{stats.get('coordinate', 0)}` 服装卡 · `{stats.get('scene', 0)}` 场景卡"
        )
    lines.extend([
        "",
        "### 复现步骤",
        "1. ",
        "2. ",
        "",
        "### 预期结果 vs 实际结果",
        "- 预期：",
        "- 实际：",
        "",
        f"### 最近报错记录（共 {len(recent_errs)} 条）",
    ])
    if not recent_errs:
        lines.append("_当前日志文件中暂无 ERROR 记录。_")
    else:
        for e in recent_errs:
            ts = e.get("ts", "")
            lg = e.get("logger", "")
            rid = f" req={e['req_id']}" if e.get("req_id") else ""
            jid = f" job={e['job_id']}" if e.get("job_id") else ""
            msg = sanitize_text(str(e.get("msg") or ""), mask_user_paths=mask)
            lines.append(f"- `{ts}` **[{lg}{rid}{jid}]** {msg}")
            if e.get("exc"):
                exc_tail = sanitize_text(str(e["exc"]), mask_user_paths=mask).splitlines()[-1]
                lines.append(f"  - 异常末尾：`{exc_tail}`")
    return "\n".join(lines) + "\n"


def build_diagnostic_bundle(
    cfg: dict[str, Any],
    *,
    stats: dict[str, Any] | None = None,
    path_status: dict[str, Any] | None = None,
    plugin_summary: dict[str, Any] | None = None,
    logs_dir: Path | None = None,
    save_to_disk: bool = False,
) -> dict[str, Any]:
    """构建脱敏 Bug 诊断包（ZIP 字节 + 可选落盘至 runtime/logs/exports/）。"""
    st = get_diagnostics_status(logs_dir)
    ldir = Path(st["logs_dir"])
    d_cfg = (cfg or {}).get("debug") or {}
    mask_paths = bool(d_cfg.get("sanitize_exports", True))

    now_tag = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"cmm_diagnostics_{now_tag}.zip"

    env_payload = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "app_version": APP_VERSION,
        "session_id": st["session_id"],
        "started_at": st["started_at"],
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
        },
        "python": platform.python_version(),
        "packages": {
            "fastapi": _pkg_version("fastapi"),
            "uvicorn": _pkg_version("uvicorn"),
            "pydantic": _pkg_version("pydantic"),
            "pywebview": _pkg_version("pywebview"),
        },
        "diagnostics_status": sanitize_obj(st, mask_user_paths=mask_paths),
        "index_stats": stats or {},
        "path_validation": {
            k: {"exists": bool(v.get("exists")), "is_dir": bool(v.get("is_dir")), "derived": bool(v.get("derived"))}
            for k, v in (path_status or {}).items()
            if isinstance(v, dict)
        },
    }

    sanitized_cfg = sanitize_obj(copy.deepcopy(cfg or {}), mask_user_paths=mask_paths)
    md_report = build_bug_report_markdown(cfg, stats=stats, logs_dir=ldir)

    buf = io.BytesIO()
    included_files: list[str] = []
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("environment.json", json.dumps(env_payload, ensure_ascii=False, indent=2))
        included_files.append("environment.json")

        zf.writestr("config_sanitized.json", json.dumps(sanitized_cfg, ensure_ascii=False, indent=2))
        included_files.append("config_sanitized.json")

        zf.writestr("bug_report_template.md", md_report)
        included_files.append("bug_report_template.md")

        if plugin_summary is not None:
            zf.writestr(
                "plugins_summary.json",
                json.dumps(sanitize_obj(plugin_summary, mask_user_paths=mask_paths), ensure_ascii=False, indent=2),
            )
            included_files.append("plugins_summary.json")

        # 刷新并打包 app.log 与 events.jsonl（含最近 2 个滚动归档）
        with _LOG_LOCK:
            for h in logging.getLogger("cmm").handlers:
                try:
                    h.flush()
                except Exception:
                    pass
        candidates = [
            "app.log",
            "app.log.1",
            "app.log.2",
            "events.jsonl",
            "events.jsonl.1",
            "events.jsonl.2",
        ]
        max_bundle_log = 4 * 1024 * 1024
        for fname in candidates:
            fp = ldir / fname
            if not fp.is_file():
                continue
            try:
                fsize = fp.stat().st_size
                with fp.open("rb") as fh:
                    if fsize > max_bundle_log:
                        fh.seek(fsize - max_bundle_log)
                        fh.readline()
                    raw_txt = fh.read().decode("utf-8", errors="replace")
                clean_txt = sanitize_text(raw_txt, mask_user_paths=mask_paths)
                zf.writestr(f"logs/{fname}", clean_txt.encode("utf-8"))
                included_files.append(f"logs/{fname}")
            except OSError:
                continue

    zip_bytes = buf.getvalue()
    saved_path = ""
    if save_to_disk:
        exp_dir = ldir / "exports"
        exp_dir.mkdir(parents=True, exist_ok=True)
        out_file = exp_dir / filename
        out_file.write_bytes(zip_bytes)
        saved_path = str(out_file)

    log_event(
        "diagnostics",
        logging.INFO,
        f"已生成 Bug 诊断包：{filename}",
        extra={"size_bytes": len(zip_bytes), "files": len(included_files), "sanitized": mask_paths},
    )

    return {
        "filename": filename,
        "bytes": zip_bytes,
        "size_bytes": len(zip_bytes),
        "saved_path": saved_path,
        "included_files": included_files,
        "sanitized": mask_paths,
        "markdown": md_report,
    }
