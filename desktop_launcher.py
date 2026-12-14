import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn


def _resource_dir() -> str:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS  # type: ignore[attr-defined]
    return os.path.dirname(os.path.abspath(__file__))


def _open_app_window(url: str) -> None:
    for _ in range(30):
        try:
            with urllib.request.urlopen(f"{url}/mt5/health", timeout=1) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.3)

    for browser in ("msedge", "chrome"):
        exe = shutil.which(browser)
        if not exe and sys.platform == "win32":
            candidates = [
                rf"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                rf"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                rf"C:\Program Files\Google\Chrome\Application\chrome.exe",
                rf"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            ]
            exe = next((p for p in candidates if os.path.exists(p)), None)
        if exe:
            subprocess.Popen([exe, f"--app={url}"])
            return
    webbrowser.open(url)


def main() -> None:
    base = _resource_dir()
    if base not in sys.path:
        sys.path.insert(0, base)

    import bridge_server

    url = "http://127.0.0.1:8000"
    threading.Thread(target=_open_app_window, args=(url,), daemon=True).start()
    uvicorn.run(bridge_server.app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()
