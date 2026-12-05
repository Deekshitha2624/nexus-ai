from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "dashboard"
    if mode == "api":
        subprocess.run(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--reload"],
            cwd=str(ROOT_DIR),
            check=True,
        )
    elif mode == "dashboard":
        subprocess.run(
            [sys.executable, "-m", "streamlit", "run", "app/dashboard/streamlit_app.py"],
            cwd=str(ROOT_DIR),
            check=True,
        )
    else:
        print("Usage: python run.py [dashboard|api]")
        sys.exit(1)


if __name__ == "__main__":
    main()
