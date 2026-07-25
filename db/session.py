"""Engine e sessionmaker do SQLAlchemy.

Lê `DATABASE_URL` do `.env` (ou do ambiente). Ver `.env.example` para o formato
esperado — por padrão `postgresql+psycopg://legis:legis@localhost:5432/legis_transparencia`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL não definida. Copie .env.example para .env e ajuste a conexão."
    )

engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)

SessionLocal = sessionmaker(
    bind=engine,
    class_=Session,
    autoflush=False,
    expire_on_commit=False,
)


def get_session() -> Iterator[Session]:
    """Fornece uma sessão e garante o fechamento (uso como dependência do FastAPI)."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
