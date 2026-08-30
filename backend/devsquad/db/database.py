"""
SQLAlchemy engine/session setup. Import `get_db` as a FastAPI dependency,
or use `SessionLocal()` directly in scripts/workers.
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from devsquad.config import settings

engine = create_engine(settings.DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
