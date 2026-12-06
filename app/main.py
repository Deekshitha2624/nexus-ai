from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.leads_routes import leads_router
from app.api.pipeline_routes import pipeline_router
from app.api.routes import router
from app.api.v2_routes import v2_router
from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection, init_db
from app.outreach.auto_send import auto_send_enabled, run_auto_outreach

WEB_DIR = Path(__file__).resolve().parent / "web"


def _auto_send_loop(stop: threading.Event) -> None:
    interval = max(5, int(os.getenv("AUTO_SEND_INTERVAL_MINUTES", "60"))) * 60
    while not stop.wait(interval):
        try:
            with get_connection() as conn:
                ensure_v2_schema(conn)
                run_auto_outreach(conn)
        except Exception:  # keep the loop alive; errors are visible via /api/outreach/auto-run
            continue


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    with get_connection() as conn:
        ensure_v2_schema(conn)
    stop = threading.Event()
    if auto_send_enabled():
        threading.Thread(target=_auto_send_loop, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(
    title="NEXUS AI — Zero-Budget Agentic B2B Lead Intelligence",
    version="3.0.0",
    lifespan=lifespan,
)
app.include_router(router)
app.include_router(v2_router)
app.include_router(leads_router)
app.include_router(pipeline_router)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
