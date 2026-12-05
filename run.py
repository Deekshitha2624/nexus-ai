from __future__ import annotations

import sys
import threading
import time
import webbrowser

import uvicorn

HOST = "127.0.0.1"
PORT = 8000


def _open_browser_when_ready() -> None:
    time.sleep(1.5)
    webbrowser.open(f"http://{HOST}:{PORT}/")


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if mode not in {"serve", "api", "dashboard"}:
        print("Usage: python run.py [serve|dashboard|api]")
        sys.exit(1)
    if mode in {"serve", "dashboard"}:
        threading.Thread(target=_open_browser_when_ready, daemon=True).start()
    print(f"NEXUS AI dashboard + API: http://{HOST}:{PORT}/   (API docs: /docs)")
    uvicorn.run("app.main:app", host=HOST, port=PORT, reload=False)


if __name__ == "__main__":
    main()
