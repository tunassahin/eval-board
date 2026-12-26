"""Eval Board: upload model answers, get them graded, compare on a leaderboard.

    uvicorn app.main:create_app --factory --reload
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import api, web
from .benchmarks import load_all
from .config import Settings
from .db import Database
from .guard import Guard, Throttle


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="Eval Board", version="0.1.0",
                  description="Verifiable engineering benchmarks for AI models. "
                              "Authenticate with `Authorization: Bearer <api key>`.",
                  docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
    app.state.settings = settings
    app.state.db = Database(settings.database_url)
    app.state.benchmarks = load_all(settings.benchmarks_dir)
    app.state.wrong_logins = Throttle(limit=10, window=15 * 60)      # per account
    app.state.signups = Throttle(limit=60, window=3600)              # for the whole site

    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key,
                       session_cookie="evalboard", same_site="lax",
                       https_only=settings.secure_cookies, max_age=14 * 24 * 3600)
    app.add_middleware(Guard, https=settings.secure_cookies)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"),
              name="static")
    app.include_router(api.router)
    app.include_router(web.router)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        return {"ok": True, "benchmarks": len(app.state.benchmarks)}

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if exc.status_code == 303 and exc.headers:
            return RedirectResponse(exc.headers["Location"], 303)
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, exc.status_code,
                                headers=exc.headers)
        # Look the user up again: the route's own session is gone by now, and the
        # header should still show who is logged in on a 404 or 403 page.
        with app.state.db.sessions() as db:
            user = web.current_user(request, db)
            return web.render(request, "error.html", user, exc.status_code,
                              code=exc.status_code, message=exc.detail)

    return app

