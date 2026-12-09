"""
Database connection and session management
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from contextlib import contextmanager
from typing import Generator

from app.config import settings

# Some hosting providers use the historical PostgreSQL URL scheme.
database_url = settings.database_url
if database_url.startswith("postgres://"):
    database_url = "postgresql://" + database_url.removeprefix("postgres://")

# Create engine - SQLite-compatible settings
if database_url.startswith("sqlite"):
    # SQLite doesn't support connection pooling the same way
    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False},  # Allow multi-threaded access
        hide_parameters=True
    )
else:
    # PostgreSQL with connection pooling
    engine = create_engine(
        database_url,
        pool_size=10,
        max_overflow=20,
        pool_pre_ping=True,
        hide_parameters=True
    )

# Session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for models
Base = declarative_base()


def get_db() -> Generator[Session, None, None]:
    """
    Dependency for FastAPI routes to get database session.
    Automatically closes session after request.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def get_db_context() -> Generator[Session, None, None]:
    """
    Context manager for getting database session outside of request context.
    Use for background tasks, cron jobs, etc.
    """
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db():
    """Initialize database tables"""
    import app.models  # Register models before creating tables.
    Base.metadata.create_all(bind=engine)
