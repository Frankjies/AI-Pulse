"""Windows system tray (pystray) + native pywebview window with isolated Edge App fallback."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable

import backend.config as _cfg
from backend.config import ensure_runtime_dirs

logger = logging.getLogger("ai_pulse.desktop.tray")

_ACTIVE_WINDOW_TITLE: str = "AI Pulse - Daily AI Radar"
_LAST_APPLIED_THEME: str | None = None
_THEME_LOCK = threading.Lock()

_TITLEBAR_PALETTES: dict[str, dict[str, Any]] = {
    "dark": {
        "immersive_dark": 1,
        "caption": "#0A0B0F",
        "text": "#ECEFF4",
        "border": "#1F2430",
    },
    "light": {
        "immersive_dark": 0,
        "caption": "#F5F1E8",
        "text": "#1A1917",
        "border": "#DCD5C7",
    },
}


def _find_edge_exe() -> str | None:
    """Locate Microsoft Edge on Windows for isolated --app mode fallback."""
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for path in candidates:
        if path and Path(path).exists():
            return str(path)
    return None


def launch_edge_app(url: str) -> subprocess.Popen[Any] | None:
    """Open AI Pulse in an isolated Edge App window (--user-data-dir=data/edge)."""
    ensure_runtime_dirs()
    edge_exe = _find_edge_exe()
    if not edge_exe:
        webbrowser.open(url)
        return None
    try:
        edge_dir = _cfg.EDGE_PROFILE_DIR
        edge_dir.mkdir(parents=True, exist_ok=True)
        return subprocess.Popen(
            [
                edge_exe,
                f"--app={url}",
                f"--user-data-dir={edge_dir}",
                "--window-size=1360,880",
                "--no-first-run",
            ],
            close_fds=True,
        )
    except Exception as exc:
        logger.warning("Failed to launch isolated Edge app window: %s", exc)
        webbrowser.open(url)
        return None


def _create_tray_icon_image():
    """Load the curated Obsidian Astrolabe app icon for the system tray, with Pillow fallback."""
    from PIL import Image, ImageDraw

    candidates = [
        _cfg.BASE_DIR / "assets" / "ai_pulse_logo.png",
        _cfg.BUNDLE_DIR / "assets" / "ai_pulse_logo.png",
        _cfg.STATIC_DIR / "assets" / "ai_pulse_logo.png",
        _cfg.BASE_DIR / "assets" / "ai_pulse.ico",
        _cfg.BUNDLE_DIR / "assets" / "ai_pulse.ico",
    ]
    for path in candidates:
        if path.exists():
            try:
                with Image.open(path) as im:
                    return im.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
            except Exception as exc:
                logger.debug("Could not load tray icon from %s: %s", path, exc)

    img = Image.new("RGBA", (64, 64), (15, 23, 42, 255))
    draw = ImageDraw.Draw(img)
    # Outer radar ring
    draw.ellipse((6, 6, 58, 58), outline=(56, 189, 248, 220), width=3)
    # Middle ring
    draw.ellipse((17, 17, 47, 47), outline=(251, 191, 36, 220), width=2)
    # Core pulse dot
    draw.ellipse((26, 26, 38, 38), fill=(56, 189, 248, 255))
    return img


def _set_windows_app_user_model_id(app_id: str = "AIPulse.Desktop.App") -> None:
    """Assign an explicit Windows AppUserModelID so Taskbar separates AI Pulse from pythonw.exe."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception as exc:
        logger.debug("SetCurrentProcessExplicitAppUserModelID skipped: %s", exc)


def _find_app_icon_ico() -> Path | None:
    """Locate ai_pulse.ico across Dev, Frozen Portable, and Frozen Installed modes."""
    for path in (
        _cfg.BASE_DIR / "assets" / "ai_pulse.ico",
        _cfg.BUNDLE_DIR / "assets" / "ai_pulse.ico",
        _cfg.STATIC_DIR / "favicon.ico",
    ):
        if path.exists():
            return path
    return None


def _hex_to_colorref(hex_rgb: str) -> int:
    """Convert '#RRGGBB' (or 'RRGGBB') hex string into Win32 COLORREF (0x00BBGGRR)."""
    cleaned = str(hex_rgb or "").strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Expected 6-digit hex color '#RRGGBB', got {hex_rgb!r}")
    r = int(cleaned[0:2], 16)
    g = int(cleaned[2:4], 16)
    b = int(cleaned[4:6], 16)
    return (b << 16) | (g << 8) | r


def _find_own_window_hwnd(window_title: str | None = None) -> int:
    """Locate this process's own top-level Win32 window matching `window_title`."""
    if os.name != "nt":
        return 0
    target_title = window_title or _ACTIVE_WINDOW_TITLE
    try:
        import ctypes

        user32 = ctypes.windll.user32
        my_pid = os.getpid()

        GetWindowThreadProcessId = user32.GetWindowThreadProcessId
        GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        GetWindowThreadProcessId.restype = ctypes.c_ulong

        GetWindowTextLengthW = user32.GetWindowTextLengthW
        GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        GetWindowTextLengthW.restype = ctypes.c_int

        GetWindowTextW = user32.GetWindowTextW
        GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        GetWindowTextW.restype = ctypes.c_int

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        EnumWindows = user32.EnumWindows
        EnumWindows.argtypes = [WNDENUMPROC, ctypes.c_void_p]
        EnumWindows.restype = ctypes.c_bool

        matched: list[int] = []

        @WNDENUMPROC
        def _cb(candidate_hwnd: int, _lparam: int) -> bool:
            pid = ctypes.c_ulong(0)
            GetWindowThreadProcessId(candidate_hwnd, ctypes.byref(pid))
            if pid.value != my_pid:
                return True
            length = GetWindowTextLengthW(candidate_hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            GetWindowTextW(candidate_hwnd, buf, length + 1)
            if buf.value == target_title:
                matched.append(int(candidate_hwnd))
                return False
            return True

        EnumWindows(_cb, 0)
        return matched[0] if matched else 0
    except Exception as exc:
        logger.debug("_find_own_window_hwnd skipped: %s", exc)
        return 0


def apply_windows_titlebar_theme(
    theme: str = "dark",
    window_title: str | None = None,
    retries: int = 1,
) -> bool:
    """Sync the native Windows pywebview titlebar chrome to AI Pulse's Dark or Light theme."""
    global _LAST_APPLIED_THEME
    if os.name != "nt":
        return False

    target_title = window_title or _ACTIVE_WINDOW_TITLE
    resolved = "light" if str(theme or "").strip().lower() == "light" else "dark"
    palette = _TITLEBAR_PALETTES[resolved]
    attempts = max(1, int(retries))

    try:
        import ctypes

        hwnd = 0
        for attempt in range(attempts):
            hwnd = _find_own_window_hwnd(target_title)
            if hwnd:
                break
            if attempt + 1 < attempts:
                time.sleep(0.15)
        if not hwnd:
            return False

        dwmapi = ctypes.windll.dwmapi
        DwmSetWindowAttribute = dwmapi.DwmSetWindowAttribute
        DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        DwmSetWindowAttribute.restype = ctypes.c_long

        DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = 19
        DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        DWMWA_BORDER_COLOR = 34
        DWMWA_CAPTION_COLOR = 35
        DWMWA_TEXT_COLOR = 36

        any_ok = False
        dark_val = ctypes.c_int(int(palette["immersive_dark"]))
        hr = DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_val),
            ctypes.sizeof(dark_val),
        )
        if hr != 0:
            hr = DwmSetWindowAttribute(
                hwnd,
                DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1,
                ctypes.byref(dark_val),
                ctypes.sizeof(dark_val),
            )
        if hr == 0:
            any_ok = True

        for attr_id, hex_color in (
            (DWMWA_CAPTION_COLOR, palette["caption"]),
            (DWMWA_TEXT_COLOR, palette["text"]),
            (DWMWA_BORDER_COLOR, palette["border"]),
        ):
            color_val = ctypes.c_uint32(_hex_to_colorref(hex_color))
            hr_color = DwmSetWindowAttribute(
                hwnd,
                attr_id,
                ctypes.byref(color_val),
                ctypes.sizeof(color_val),
            )
            if hr_color == 0:
                any_ok = True

        user32 = ctypes.windll.user32
        SetWindowPos = user32.SetWindowPos
        SetWindowPos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        SetWindowPos.restype = ctypes.c_bool

        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_FRAMECHANGED = 0x0020
        SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )

        with _THEME_LOCK:
            _LAST_APPLIED_THEME = resolved
        return any_ok
    except Exception as exc:
        logger.debug("Optional Win32 titlebar theme sync skipped: %s", exc)
        return False


def _apply_windows_window_icon(window_title: str, timeout_s: float = 6.0) -> None:
    """Best-effort startup watcher: apply dark DWM titlebar from frame 1 + HiDPI WM_SETICON."""
    if os.name != "nt":
        return
    ico_path = _find_app_icon_ico()

    def _worker() -> None:
        try:
            import ctypes

            # Immediately paint Obsidian Ink dark titlebar as soon as HWND appears
            retries = max(1, int(round(timeout_s / 0.15)))
            apply_windows_titlebar_theme("dark", window_title=window_title, retries=retries)

            if ico_path is None:
                return

            hwnd = _find_own_window_hwnd(window_title)
            if not hwnd:
                return

            # Let WinForms finish initial handle creation before reinforcing HiDPI icons
            time.sleep(0.25)

            user32 = ctypes.windll.user32
            LoadImageW = user32.LoadImageW
            LoadImageW.argtypes = [
                ctypes.c_void_p,
                ctypes.c_wchar_p,
                ctypes.c_uint,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            ]
            LoadImageW.restype = ctypes.c_void_p

            SendMessageW = user32.SendMessageW
            SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
            SendMessageW.restype = ctypes.c_ssize_t

            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            hicon_small = LoadImageW(None, str(ico_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            hicon_big = LoadImageW(None, str(ico_path), IMAGE_ICON, 64, 64, LR_LOADFROMFILE)
            if hicon_small:
                SendMessageW(hwnd, WM_SETICON, 0, hicon_small)
            if hicon_big:
                SendMessageW(hwnd, WM_SETICON, 1, hicon_big)
        except Exception as exc:
            logger.debug("Optional Win32 window icon/theme apply skipped: %s", exc)

    threading.Thread(target=_worker, name="ai-pulse-win-icon", daemon=True).start()


def start_tray_icon(
    url: str,
    on_open: Callable[[], None],
    on_sync: Callable[[], None],
    on_quit: Callable[[], None],
):
    """Start pystray system tray icon in a background thread. Returns icon object or None."""
    try:
        import pystray

        image = _create_tray_icon_image()
        menu = pystray.Menu(
            pystray.MenuItem("打开 AI Pulse", lambda icon, item: on_open(), default=True),
            pystray.MenuItem("立即同步今日信号", lambda icon, item: on_sync()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda icon, item: on_quit()),
        )
        icon = pystray.Icon("ai_pulse", image, "AI Pulse — 每日 AI 灵感雷达", menu)
        thread = threading.Thread(target=icon.run, name="ai-pulse-tray", daemon=True)
        thread.start()
        return icon
    except ImportError:
        logger.info("pystray or Pillow unavailable; skipping system tray icon")
        return None
    except Exception as exc:
        logger.warning("System tray icon failed to start: %s", exc)
        return None


def run_desktop_shell(url: str, trigger_sync_fn: Callable[[], None]) -> None:
    """
    Launch desktop shell:
      1. System tray icon via pystray (if available)
      2. Primary native window via pywebview (WebView2 on Windows)
      3. Automatic fallback to isolated Edge --app --user-data-dir=<data_dir>/edge
    """
    _set_windows_app_user_model_id("AIPulse.Desktop.App")
    stop_event = threading.Event()
    webview_window = None

    def _trigger_sync() -> None:
        threading.Thread(target=trigger_sync_fn, daemon=True).start()

    # Try native pywebview first
    tray_holder: dict[str, object] = {}

    def _stop_icon(holder: dict[str, object]) -> None:
        icon = holder.pop("icon", None)
        if icon is not None:
            try:
                icon.stop()  # type: ignore[attr-defined]
            except Exception:
                pass

    try:
        import webview  # type: ignore

        def _open_window() -> None:
            if webview_window is not None:
                try:
                    webview_window.restore()
                    webview_window.show()
                    return
                except Exception:
                    pass
            launch_edge_app(url)

        def _quit_app() -> None:
            stop_event.set()
            _stop_icon(tray_holder)
            if webview_window is not None:
                try:
                    webview_window.destroy()
                except Exception:
                    pass

        ico_path = _find_app_icon_ico()
        tray_holder["icon"] = start_tray_icon(url, _open_window, _trigger_sync, _quit_app)
        global _ACTIVE_WINDOW_TITLE
        window_title = "AI Pulse - Daily AI Radar"
        _ACTIVE_WINDOW_TITLE = window_title
        webview_window = webview.create_window(
            title=window_title,
            url=url,
            width=1380,
            height=880,
            min_size=(960, 640),
            background_color="#0A0B0F",
        )
        _apply_windows_window_icon(window_title)
        webview_storage_dir = _cfg.DATA_DIR / "webview2"
        webview_storage_dir.mkdir(parents=True, exist_ok=True)
        webview.start(
            gui="edgechromium",
            debug=False,
            icon=str(ico_path) if ico_path else None,
            private_mode=False,
            storage_path=str(webview_storage_dir),
        )
        # Clean up tray when window closes
        _stop_icon(tray_holder)
        return
    except Exception as exc:
        # Stop any tray icon created before pywebview failed so Edge fallback never creates duplicates
        _stop_icon(tray_holder)
        logger.info("pywebview unavailable or exited (%s); launching isolated Edge App window", exc)

    # Fallback: isolated Edge App window + pystray keeping server alive
    tray_holder_fb: dict[str, object] = {}

    def _open_edge() -> None:
        launch_edge_app(url)

    def _quit_fb() -> None:
        stop_event.set()
        _stop_icon(tray_holder_fb)

    tray_holder_fb["icon"] = start_tray_icon(url, _open_edge, _trigger_sync, _quit_fb)
    proc = launch_edge_app(url)

    try:
        if tray_holder_fb["icon"] is None:
            if proc is not None:
                proc.wait()
        else:
            while not stop_event.is_set():
                stop_event.wait(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        _stop_icon(tray_holder_fb)
