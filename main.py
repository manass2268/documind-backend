import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from core.database import Base, engine
from core import models  # noqa: F401 - ensures all tables register on Base.metadata
from routers import ai, auth, super_admin

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("main")


def run_startup_schema_sync() -> None:
    """
    Creates missing tables and safely adds multi-tenant columns
    to pre-existing tables without dropping existing data.
    """
    Base.metadata.create_all(bind=engine)

    migration_statements = [
        """
        CREATE TABLE IF NOT EXISTS colleges (
            college_id SERIAL PRIMARY KEY,
            college_code VARCHAR(50) UNIQUE,
            college_name VARCHAR(200) NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ DEFAULT NOW()
        );
        """,
        """
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE RESTRICT;
        """,
        "CREATE INDEX IF NOT EXISTS ix_users_college_id ON users(college_id);",
        """
        ALTER TABLE departments
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE,
        ADD COLUMN IF NOT EXISTS managed_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
        """,
        """
        ALTER TABLE courses
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE,
        ADD COLUMN IF NOT EXISTS managed_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
        """,
        """
        ALTER TABLE trainers
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE,
        ADD COLUMN IF NOT EXISTS managed_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
        """,
        """
        ALTER TABLE batches
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE,
        ADD COLUMN IF NOT EXISTS managed_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
        """,
        """
        ALTER TABLE sections
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE,
        ADD COLUMN IF NOT EXISTS managed_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
        """,
        """
        ALTER TABLE subjects
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE,
        ADD COLUMN IF NOT EXISTS managed_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
        """,
        """
        ALTER TABLE teaching_assignments
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE;
        """,
        """
        ALTER TABLE students
        ADD COLUMN IF NOT EXISTS student_id SERIAL,
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE,
        ADD COLUMN IF NOT EXISTS managed_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
        """,
        """
        ALTER TABLE student_enrollments
        ADD COLUMN IF NOT EXISTS college_id INTEGER REFERENCES colleges(college_id) ON DELETE CASCADE,
        ADD COLUMN IF NOT EXISTS student_id INTEGER;
        """,
    ]

    with engine.begin() as conn:
        for stmt in migration_statements:
            try:
                conn.execute(text(stmt))
            except Exception as exc:
                logger.warning("Schema sync statement skipped: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    run_startup_schema_sync()
    logger.info("Database tables and multi-tenant columns verified successfully.")
    yield


app = FastAPI(
    title="DocuMind API",
    version="3.1.0",
    lifespan=lifespan,
)

allowed_origins = [
    "https://documinds-ai.vercel.app",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]

extra_origin = os.getenv("FRONTEND_URL", "").strip()
if extra_origin and extra_origin not in allowed_origins:
    allowed_origins.append(extra_origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled Exception: %s", exc)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


@app.get("/")
def health_check():
    return {
        "status": "online",
        "service": "DocuMind Backend",
        "version": "3.1.0",
    }


app.include_router(auth.router, prefix="/api/auth")
app.include_router(ai.router, prefix="/api/ai")
app.include_router(super_admin.router, prefix="/api/super-admin")
