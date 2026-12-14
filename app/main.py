from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.config import settings
from app.db import db_manager
from app.scheduler import create_scheduler, trigger_startup_catchup_async

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db_manager.initialize()
    scheduler = None
    if settings.enable_scheduler:
        scheduler = create_scheduler()
        scheduler.start()
        trigger_startup_catchup_async()
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        db_manager.close()


app = FastAPI(
    title="A股盘后选股与复盘工作台",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def optional_token_guard(request: Request, call_next):
    token = settings.auth_token.strip()
    if token and request.url.path.startswith("/api/"):
        auth_header = request.headers.get("Authorization", "")
        if auth_header != f"Bearer {token}":
            return JSONResponse(status_code=401, content={"code": "UNAUTHORIZED", "detail": "Invalid token"})
    return await call_next(request)


app.include_router(router)

# Serve built Vue 3 SPA when frontend/dist exists (single-container deployment)
if settings.frontend_dist_dir.exists():
    assets_dir = settings.frontend_dist_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        candidate = settings.frontend_dist_dir / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(settings.frontend_dist_dir / "index.html")
