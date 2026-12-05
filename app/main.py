from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.api.v2_routes import v2_router
from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection, init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    with get_connection() as conn:
        ensure_v2_schema(conn)
    yield


app = FastAPI(
    title="NEXUS AI — Zero-Budget Agentic B2B Lead Intelligence",
    version="2.0.0",
    lifespan=lifespan,
)
app.include_router(router)
app.include_router(v2_router)
