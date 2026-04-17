# -*- coding: utf-8 -*-
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
import json
import sys
import tempfile
from threading import Lock
from typing import Any

from config import APP_SHORT_NAME, BASE_DIR


LOG_QUEUE_LIMIT = 1000
log_queue: deque[str] = deque(maxlen=LOG_QUEUE_LIMIT)

_LOG_LOCK = Lock()
_LOG_DIR: Path | None = None
_LOG_DIR_ERROR = ""
_LOG_DIR_WARNING_EMITTED = False


def _week_bounds(current: datetime | None = None) -> tuple[datetime, datetime]:
    now = current or datetime.now()
    start = now - timedelta(days=now.weekday())
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=6)
    return start, end


def _candidate_log_dirs() -> list[Path]:
    candidates = [
        BASE_DIR / "log",
        Path.cwd() / "log",
        Path.home() / f"{APP_SHORT_NAME}_logs",
        Path(tempfile.gettempdir()) / APP_SHORT_NAME / "log",
    ]

    deduplicated: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate.resolve(strict=False)).lower()
        if key not in seen:
            seen.add(key)
            deduplicated.append(candidate)
    return deduplicated


def _probe_log_dir(candidate: Path):
    candidate.mkdir(parents=True, exist_ok=True)
    probe = candidate / ".write_test"
    with probe.open("a", encoding="utf-8", newline="\n"):
        pass
    try:
        probe.unlink(missing_ok=True)
    except Exception:
        pass


def _resolve_log_dir() -> Path:
    global _LOG_DIR, _LOG_DIR_ERROR

    if _LOG_DIR is not None:
        return _LOG_DIR

    with _LOG_LOCK:
        if _LOG_DIR is not None:
            return _LOG_DIR

        errors: list[str] = []
        for candidate in _candidate_log_dirs():
            try:
                _probe_log_dir(candidate)
                _LOG_DIR = candidate
                _LOG_DIR_ERROR = "; ".join(errors)
                return _LOG_DIR
            except Exception as exc:
                errors.append(f"{candidate}: {exc}")

        fallback = Path(tempfile.gettempdir()) / APP_SHORT_NAME / "log"
        _probe_log_dir(fallback)
        _LOG_DIR = fallback
        _LOG_DIR_ERROR = "; ".join(errors)
        return _LOG_DIR


def get_log_file_path(current: datetime | None = None) -> Path:
    start, end = _week_bounds(current)
    filename = f"{APP_SHORT_NAME}_{start.strftime('%Y-%m-%d')}_{end.strftime('%Y-%m-%d')}.log"
    path = _resolve_log_dir() / filename
    path.touch(exist_ok=True)
    return path


def _format_log_lines(message: str, timestamp: str) -> list[str]:
    lines = message.splitlines() or [message]
    return [f"[{timestamp}] {line}" if line else f"[{timestamp}]" for line in lines]


def _emit_warning_once():
    global _LOG_DIR_WARNING_EMITTED
    if _LOG_DIR_WARNING_EMITTED or not _LOG_DIR_ERROR:
        return
    _LOG_DIR_WARNING_EMITTED = True
    warning = f"[LOGGER] fallback log dir in use; previous candidates failed: {_LOG_DIR_ERROR}"
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_queue.append(f"[{timestamp}] {warning}")
    try:
        sys.stderr.write(warning + "\n")
    except Exception:
        pass


def log(msg: str, extra: str = ""):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    message = msg if not extra else f"{msg} | {extra}"
    lines = _format_log_lines(message, timestamp)
    log_queue.extend(lines)

    try:
        _emit_warning_once()
        with get_log_file_path().open("a", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as exc:
        fallback_line = f"[{timestamp}] [LOGGER] write failed: {exc}"
        log_queue.append(fallback_line)
        try:
            sys.stderr.write(fallback_line + "\n")
        except Exception:
            pass


def log_json(title: str, payload: Any):
    try:
        formatted = json.dumps(payload, indent=2, ensure_ascii=False)
    except TypeError:
        formatted = json.dumps(str(payload), indent=2, ensure_ascii=False)
    log(f"{title}\n{formatted}")


def read_recent_logs(limit: int = LOG_QUEUE_LIMIT) -> str:
    try:
        with get_log_file_path().open("r", encoding="utf-8") as f:
            recent_lines = deque(f, maxlen=limit)
        return "".join(recent_lines).rstrip()
    except Exception:
        return "\n".join(log_queue)
