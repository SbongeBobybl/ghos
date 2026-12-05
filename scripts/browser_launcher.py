"""Local browser launch with an application-only Windows profile and no token changes."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse
import urllib.request
import webbrowser
from backend.runtime_paths import runtime_data_dir
from scripts.windows_security import current_process_elevated, current_process_integrity_rid

_feedback = threading.local()
_browser_processes = []  # Keep handles until process exit, without owning/closing browser windows.

def last_browser_error() -> str | None:
    return getattr(_feedback, "error", None)

def installed_windows_browsers():
    """Known installation locations only, never an arbitrary PATH command or shell string."""
    candidates = []
    for brand, relative in (("edge", "Microsoft/Edge/Application/msedge.exe"),
                            ("chrome", "Google/Chrome/Application/chrome.exe")):
        for variable in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            base = os.environ.get(variable)
            if base:
                candidate = Path(base) / relative
                if candidate.is_file():
                    candidates.append((brand, candidate.resolve()))
                    break
    return candidates

def separate_profile_allowed(brand: str) -> bool:
    """Respect mandatory browser policies. A policy may override --user-data-dir."""
    import winreg
    product = "Microsoft\\Edge" if brand == "edge" else "Google\\Chrome"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, "Software\\Policies\\" + product,
                                    0, winreg.KEY_READ | view) as key:
                    try:
                        value, _ = winreg.QueryValueEx(key, "UserDataDir")
                    except FileNotFoundError:
                        continue
                    if value is not None and str(value).strip():
                        return False
            except FileNotFoundError:
                continue
            except OSError:
                return False  # An unreadable policy is not permission to override it.
    return True

def _open_windows_browser(url: str) -> bool:
    elevation = current_process_elevated()
    if elevation is not False:
        _feedback.error = ("请用普通权限启动平台 再打开浏览器" if elevation else
                           "无法确认启动权限 请复制地址在已有浏览器中访问")
        return False
    integrity = current_process_integrity_rid()
    if integrity is None or not 0x2000 <= integrity < 0x3000:
        _feedback.error = "当前启动权限不适合自动开页 请复制地址在现有浏览器中访问"
        return False
    failures = []
    for brand, executable in installed_windows_browsers():
        if not separate_profile_allowed(brand):
            failures.append("浏览器策略限制专用配置目录")
            continue
        profile = (runtime_data_dir() / "browser" / brand).resolve()
        try:
            profile.mkdir(parents=True, exist_ok=True)
            args = [str(executable), "--user-data-dir=" + str(profile),
                    "--no-first-run", "--no-default-browser-check", "--new-window", url]
            proc = subprocess.Popen(args, shell=False, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                code = proc.wait(timeout=0.7)
            except subprocess.TimeoutExpired:
                _browser_processes.append(proc)
                return True  # Request accepted; this is not a claim that the page rendered.
            if code == 0:
                return True  # Existing application-only instance accepted the request.
            failures.append("浏览器启动进程退出 请复制地址手动访问")
        except OSError:
            failures.append("浏览器或专用配置目录无法启动 请复制地址手动访问")
    _feedback.error = failures[-1] if failures else "未找到可用的 Edge 或 Chrome 请复制地址手动访问"
    # Never fall back to the shared default profile, runas or a restart of existing browsers.
    return False

def open_browser(url: str) -> bool:
    _feedback.error = None
    parsed = urlparse(url)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
            or parsed.username is not None or parsed.password is not None):
        raise ValueError("Only a local platform URL may be opened")
    if sys.platform == "win32":
        return _open_windows_browser(url)
    try:
        if webbrowser.open(url, new=2):
            return True
    except Exception:
        pass
    _feedback.error = "浏览器未接受打开请求 请复制地址手动访问"
    return False

def wait_until_ready(port: int, *, instance: str | None = None, timeout: float = 90,
                     cancelled=None) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cancelled is not None and cancelled.is_set():
            return False
        try:
            with opener.open(f"http://127.0.0.1:{int(port)}/api/runtime/health", timeout=.6) as response:
                result = json.load(response)
            if (result.get("ok") is True and result.get("service") == "hydrogen-grid-platform"
                    and (instance is None or result.get("launch_instance") == instance)):
                return True
        except (OSError, ValueError, TypeError):
            pass
        time.sleep(.15)
    return False
