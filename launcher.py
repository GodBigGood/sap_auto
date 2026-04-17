# -*- coding: utf-8 -*-
"""
SAP Operations Automation launcher
Start with: pythonw launcher.py
"""
import os
from pathlib import Path
import subprocess
import sys
import threading
import webbrowser

from bootstrap import verify_runtime_dependencies

verify_runtime_dependencies("core", "tray", auto_install=True)

import pystray
from PIL import Image, ImageDraw

from config import APP_PASSWORD, APP_TITLE, HOST, PORT
from logger import get_log_file_path


BASE_DIR = Path(__file__).parent

_proc: subprocess.Popen | None = None
_log_fh = None
_lock = threading.Lock()


def _start_server():
    global _proc, _log_fh
    with _lock:
        if _proc and _proc.poll() is None:
            return
        python_exe = Path(sys.executable).with_name("python.exe")
        if not python_exe.exists():
            python_exe = Path(sys.executable)
        log_path = get_log_file_path()
        log_file = open(log_path, "a", encoding="utf-8", buffering=1, newline="\n")
        _log_fh = log_file
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        _proc = subprocess.Popen(
            [str(python_exe), "-m", "uvicorn", "app:app", "--host", HOST, "--port", str(PORT)],
            cwd=str(BASE_DIR),
            stdout=log_file,
            stderr=log_file,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )


def _stop_server():
    global _proc, _log_fh
    with _lock:
        if _proc and _proc.poll() is None:
            _proc.terminate()
            try:
                _proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _proc.kill()
        _proc = None
        if _log_fh:
            try:
                _log_fh.close()
            except Exception:
                pass
            _log_fh = None


def _make_icon(color: str) -> Image.Image:
    img = Image.new("RGB", (64, 64), color=color)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([7, 7, 57, 57], radius=12, fill="white")
    draw.text((18, 16), "SAP", fill=color)
    return img


def _open_home(icon, item):
    webbrowser.open(f"http://localhost:{PORT}/?pwd={APP_PASSWORD}")


def _open_customer(icon, item):
    webbrowser.open(f"http://localhost:{PORT}/customer?pwd={APP_PASSWORD}")


def _open_process(icon, item):
    webbrowser.open(f"http://localhost:{PORT}/process?pwd={APP_PASSWORD}")


def _open_log(icon, item):
    webbrowser.open(f"http://localhost:{PORT}/log?pwd={APP_PASSWORD}")


def _restart(icon, item):
    _stop_server()
    _start_server()


def _quit(icon, item):
    _stop_server()
    icon.stop()


def main():
    _start_server()
    icon = pystray.Icon(
        "sap_auto",
        _make_icon("#206760"),
        APP_TITLE,
        menu=pystray.Menu(
            pystray.MenuItem("首页 / Home", _open_home),
            pystray.MenuItem("客户新增 / Customer", _open_customer),
            pystray.MenuItem("流程中心 / Process", _open_process),
            pystray.MenuItem("日志 / Log", _open_log),
            pystray.MenuItem("重启服务 / Restart", _restart),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 / Quit", _quit),
        ),
    )
    icon.run()


if __name__ == "__main__":
    main()
