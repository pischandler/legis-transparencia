"""Fixtures de teste.

`db_session` entrega uma sessão isolada por transação: abre uma conexão, inicia
uma transação externa e vincula a sessão a ela com
`join_transaction_mode="create_savepoint"`. Assim, mesmo que o código sob teste
chame `session.commit()` (como `db.indicators._upsert` faz), o commit só libera
um savepoint interno — a transação externa é revertida no teardown e nada é
persistido no banco de desenvolvimento.

Requer um Postgres acessível via `DATABASE_URL` com o schema já migrado
(`alembic upgrade head`). Se o banco não estiver disponível, os testes que
dependem dele são pulados (skip), não quebrados.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from db.session import engine


@pytest.fixture
def db_session():
    try:
        connection = engine.connect()
    except OperationalError as exc:  # pragma: no cover - depende de ambiente
        pytest.skip(f"Banco de dados indisponível para testes: {exc}")

    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()
