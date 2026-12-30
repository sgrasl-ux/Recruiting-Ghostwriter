import atexit
import json
import logging
import sys
import threading
from pathlib import Path

import webview
from webview.dom import DOMEventHandler

from app import APP_FULL_NAME, APP_VERSION
from app.api_bridge import GhostwriterAPI
from app.config import get_app_data_dir


def _setup_logging():
    log_path = get_app_data_dir() / "app.log"
    logging.basicConfig(
        filename=str(log_path),
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        encoding="utf-8",
    )
    return logging.getLogger("ghostwriter")


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def main():
    # Ensure Windows taskbar groups & icons use our app identity instead of python.exe
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("neXtWork.RecruitingGhostwriter.2")
    except Exception:
        pass

    log = _setup_logging()
    log.info("Starting %s %s", APP_FULL_NAME, APP_VERSION)

    base_dir = get_base_dir()
    assets_dir = base_dir / "assets"
    ui_index = base_dir / "ui" / "index.html"

    api = GhostwriterAPI(assets_dir=assets_dir)
    atexit.register(api._cleanup)

    window = webview.create_window(
        title=f"{APP_FULL_NAME} ({APP_VERSION})",
        url=str(ui_index),
        js_api=api,
        width=1320,
        height=880,
        min_size=(980, 680),
        background_color="#1b2538",
    )
    api._attach_window(window)

    def _apply_win32_taskbar_icon(win_title: str, ico_path: Path):
        if not ico_path.exists():
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            ICON_SMALL = 0
            ICON_BIG = 1

            hwnd = user32.FindWindowW(None, win_title)
            if not hwnd:
                return
            cx_big = user32.GetSystemMetrics(11) or 32
            cy_big = user32.GetSystemMetrics(12) or 32
            cx_sm = user32.GetSystemMetrics(49) or 16
            cy_sm = user32.GetSystemMetrics(50) or 16
            h_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, cx_big, cy_big, LR_LOADFROMFILE)
            h_sm = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, cx_sm, cy_sm, LR_LOADFROMFILE)
            if h_big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
            if h_sm:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_sm)
        except Exception as exc:
            log.warning("Could not apply Win32 taskbar icon: %s", exc)

    def on_loaded():
        log.info("Window loaded")
        _apply_win32_taskbar_icon(f"{APP_FULL_NAME} ({APP_VERSION})", assets_dir / "app_icon.ico")
        try:
            def on_drop(e):
                files = (e.get("dataTransfer") or {}).get("files") or []
                full_paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
                if not full_paths:
                    return

                def _worker():
                    try:
                        window.evaluate_js("window.__onNativeDropStart && window.__onNativeDropStart();")
                        res = api.add_paths(full_paths)
                        payload = json.dumps(res.get("files") or [], ensure_ascii=False)
                        window.evaluate_js(f"window.__onNativeFilesDropped && window.__onNativeFilesDropped({payload});")
                    except Exception:
                        log.exception("Native drop processing failed")
                        window.evaluate_js("window.__onNativeDropEnd && window.__onNativeDropEnd();")

                threading.Thread(target=_worker, daemon=True).start()

            window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
            window.evaluate_js("window.__nativeDropEnabled = true;")
            log.info("Native drag & drop attached")
        except Exception as exc:
            log.warning("Native drag & drop unavailable (HTML5 fallback active): %s", exc)

    window.events.loaded += on_loaded

    icon_path = assets_dir / "app_icon.ico"
    start_kwargs = {"gui": "edgechromium", "debug": False, "http_server": True}
    if icon_path.exists():
        start_kwargs["icon"] = str(icon_path)

    try:
        webview.start(**start_kwargs)
    except TypeError:
        start_kwargs.pop("icon", None)
        webview.start(**start_kwargs)


if __name__ == "__main__":
    main()
