"""StageBuilder.app entry point: the server in a background thread, the interface in a native window.

Closing the window quits the app and stops the server. If the native window can't be created
(pywebview missing or broken), the interface opens in the default browser instead and the app
keeps serving until it is quit from the Dock.
"""
from __future__ import annotations

import logging
import os
import socket
import sys
import threading
import time
from pathlib import Path

LOG = Path.home() / "Library" / "Logs" / "StageBuilder.log"


def _setup_logging():
    LOG.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOG, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.stdout = sys.stderr = open(LOG, "a", buffering=1)  # LaunchServices gives us no terminal


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_stagebuilder(port: int) -> bool:
    """Return True only if `port` is actually serving StageBuilder (not another local service)."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/settings", timeout=0.6) as r:
            return r.status == 200 and b"locator_format" in r.read(4096)
    except Exception:
        return False


def _pick_port(preferred: int) -> tuple[int, bool]:
    """Return (port, already_serving_stagebuilder). Skips ports occupied by unrelated services."""
    for p in range(preferred, preferred + 30):
        if not _port_in_use(p):
            return p, False
        if _is_stagebuilder(p):
            return p, True
    return preferred, False


def _wait_up(port: int, timeout: float = 20.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if _port_in_use(port):
            return True
        time.sleep(0.1)
    return False


def main():
    _setup_logging()
    logging.info("StageBuilder starting (python %s, %s)", sys.version.split()[0], sys.executable)
    preferred = int(os.environ.get("SB_PORT", "8765"))
    port, already_up = _pick_port(preferred)
    server = None
    if already_up:
        # another StageBuilder (for example the StageBuilder.command launcher) is already serving: just show it
        logging.info("StageBuilder already serving on port %s; opening a window onto it", port)
    else:
        if port != preferred:
            logging.info("port %s occupied by another service; starting StageBuilder on port %s", preferred, port)
        import uvicorn
        from stagebuilder import server as sb
        sb.PORT = port
        server = uvicorn.Server(uvicorn.Config(sb.app, host="0.0.0.0", port=port, log_level="warning"))
        threading.Thread(target=server.run, daemon=True, name="server").start()
        if not _wait_up(port):
            logging.error("server did not start on port %s", port)
    url = f"http://127.0.0.1:{port}/"
    try:
        import webview
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
        except Exception:
            pass
        webview.create_window("StageBuilder", url, width=1440, height=920, min_size=(980, 640))
        webview.start()
        logging.info("window closed; quitting")
    except Exception:
        logging.exception("native window unavailable; using the browser")
        import webbrowser
        webbrowser.open(url)
        while True:  # keep serving until the app is quit
            time.sleep(3600)
    if server is not None:
        server.should_exit = True
        time.sleep(0.5)
    os._exit(0)


if __name__ == "__main__":
    main()
