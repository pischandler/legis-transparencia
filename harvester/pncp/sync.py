"""Sincronização idempotente dos contratos do PNCP para `contratos_pncp`
(db/enriquecimento.py).

Upsert por `id` (= `numeroControlePNCP`, a chave natural do PNCP — ver
`harvester/pncp/client.py`). Reexecuções nunca duplicam registros. Diferente do
harvester do SAPL, este módulo NUNCA remove/substitui histórico: contratos antigos
continuam relevantes para os cruzamentos de risco (Seção 8.4 do relatório técnico), e o
PNCP não expõe um sinal confiável de "contrato removido" para justificar deleção.

Uso:
    from db.session import SessionLocal
    from harvester.pncp.sync import sync_contratos_cascavel

    with SessionLocal() as session:
        inseridos, atualizados = await sync_contratos_cascavel(session)
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from db.enriquecimento import ContratoPNCP
from harvester.pncp.client import (
    DEFAULT_BASE_URL,
    DEFAULT_PAGE_SIZE,
    fetch_contratos_cascavel,
)

logger = logging.getLogger(__name__)

CHUNK_SIZE = 500


def _dedupe_by_id(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mantém a última ocorrência de cada `id` — necessário porque
    `INSERT ... ON CONFLICT` não permite afetar a mesma linha duas vezes num só
    comando, e Prefeitura/Câmara podem (em teoria) retornar o mesmo contrato se algum
    dia compartilharem CNPJ ou se a consulta se sobrepuser entre execuções."""
    deduped: dict[str, dict[str, Any]] = {}
    for row in rows:
        deduped[row["id"]] = row
    return list(deduped.values())


def _upsert_contratos(session: Session, rows: list[dict[str, Any]]) -> tuple[int, int]:
    """`INSERT ... ON CONFLICT (id) DO UPDATE` em lotes.

    Retorna `(inseridos, atualizados)`. Como o Postgres não expõe nativamente quantas
    linhas de um upsert em lote foram inserção vs. atualização, calculamos a diferença
    consultando quais `id`s já existiam ANTES do upsert — abordagem simples e correta
    para os volumes esperados (milhares, não milhões, de contratos por câmara).
    """
    if not rows:
        return (0, 0)

    rows = _dedupe_by_id(rows)
    ids = [r["id"] for r in rows]
    ja_existiam = set(
        session.scalars(select(ContratoPNCP.id).where(ContratoPNCP.id.in_(ids)))
    )

    table = ContratoPNCP.__table__
    update_cols = [c.name for c in table.columns if c.name not in ("id", "atualizado_em")]
    for i in range(0, len(rows), CHUNK_SIZE):
        chunk = rows[i : i + CHUNK_SIZE]
        stmt = pg_insert(table).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=["id"],
            set_={col: stmt.excluded[col] for col in update_cols},
        )
        session.execute(stmt)
    session.commit()

    atualizados = len(ja_existiam)
    inseridos = len(rows) - atualizados
    return (inseridos, atualizados)


async def sync_contratos_cascavel(
    session: Session,
    *,
    data_inicial: date | None = None,
    data_final: date | None = None,
    base_url: str = DEFAULT_BASE_URL,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> tuple[int, int]:
    """Busca e faz upsert dos contratos da Prefeitura + Câmara Municipal de Cascavel.

    Retorna `(inseridos, atualizados)`.
    """
    rows = await fetch_contratos_cascavel(
        data_inicial=data_inicial,
        data_final=data_final,
        base_url=base_url,
        page_size=page_size,
    )
    inseridos, atualizados = _upsert_contratos(session, rows)
    logger.info(
        "PNCP: sincronização de contratos de Cascavel concluída — %d inseridos, %d atualizados.",
        inseridos,
        atualizados,
    )
    return (inseridos, atualizados)
