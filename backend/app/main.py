from contextlib import asynccontextmanager
import logging
import os
from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from backend.app.database import client, init_database
from backend.app.routes.records import router as records_router, get_statistics

logger = logging.getLogger(__name__)

FRONTEND_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "frontend",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initializes MongoDB indexes and strict schemas at application startup."""
    init_database()
    yield


app = FastAPI(
    title="CloudDataGuard",
    description="Intelligent NoSQL Cloud-Based Data Redundancy Removal System",
    version="2.0.0",
    lifespan=lifespan,
)

# ========================================
# CORS Configuration
# ========================================
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ========================================
# Home Redirect & Favicon
# ========================================
@app.get("/", summary="Redirect to Dashboard", include_in_schema=False)
def home():
    return RedirectResponse(url="/frontend/index.html", status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    icon_path = os.path.join(FRONTEND_PATH, "favicon.svg")
    if os.path.exists(icon_path):
        return FileResponse(icon_path, media_type="image/svg+xml")
    return JSONResponse(status_code=status.HTTP_204_NO_CONTENT, content=None)


# ========================================
# Database Status
# ========================================
@app.get("/database-status", summary="Check MongoDB Connection Health")
def database_status():
    try:
        client.admin.command("ping")
        return {
            "database": "MongoDB",
            "status": "connected",
        }
    except Exception:
        logger.exception("MongoDB connection health check failed")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "database": "MongoDB",
                "status": "connection failed",
            },
        )


# ========================================
# Stats Root Alias (Syllabus Requirement)
# ========================================
@app.get("/stats", summary="Root Stats Alias")
def root_stats():
    return get_statistics()


# ========================================
# Records Router
# ========================================
app.include_router(records_router)


# ========================================
# Frontend Static Files
# ========================================
if os.path.exists(FRONTEND_PATH):
    app.mount(
        "/frontend",
        StaticFiles(directory=FRONTEND_PATH, html=True),
        name="frontend",
    )
