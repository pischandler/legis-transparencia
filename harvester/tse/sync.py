"""Sincronização das doações de campanha do TSE para `doacoes_campanha_tse`.

Upsert idempotente pela chave natural `(candidato_sq_candidato,
sq_receita_origem, valor, data_doacao, descricao_receita)` — ver a docstring de
`DoacaoCampanhaTse` (`db/enriquecimento.py`) sobre por que `sq_receita_origem`
sozinho não basta.

Não cria nenhum vínculo com `parlamentares` — cruzamento por nome é uma etapa
própria e posterior, fora do escopo deste harvester.

    from pathlib import Path
    from db.session import SessionLocal
    from harvester.tse.sync import sync_doacoes_campanha

    with SessionLocal() as session:
        n = await sync_doacoes_campanha(
            session,
            ano=2024,
            uf="PR",
            cargo="Vereador",
            municipio="Cascavel",
            cache_dir=Path("data/tse"),
        )
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from db.enriquecimento import DoacaoCampanhaTse
from db.privacy import hash_cpf, normalizar_cnpj
from harvester.tse.client import (
    ReceitaCandidatoTse,
    baixar_zip_prestacao_contas,
    extrair_csv_receitas,
    filtrar_doacoes,
)

logger = logging.getLogger(__name__)

CONFLICT_COLS = [
    "candidato_sq_candidato",
    "sq_receita_origem",
    "valor",
    "data_doacao",
    "descricao_receita",
]


def _linha_para_row(receita: ReceitaCandidatoTse) -> dict[str, Any]:
    doc = receita.documento_doador
    if doc is None:
        cnpj_cpf_doador = None
        tipo_documento = None
    elif len(doc) == 11:
        cnpj_cpf_doador = hash_cpf(doc)
        tipo_documento = "CPF"
    elif len(doc) == 14:
        cnpj_cpf_doador = normalizar_cnpj(doc)
        tipo_documento = "CNPJ"
    else:
        # Formato inesperado (nem 11 nem 14 dígitos, e não é o sentinela "-1"
        # já tratado em ReceitaCandidatoTse) — não arrisca hashear/expor algo
        # que não sabemos classificar; registra e segue sem doador identificado.
        logger.warning(
            "Documento de doador com formato inesperado (%d dígitos), tratado "
            "como não identificado: sq_receita=%s",
            len(doc),
            receita.sq_receita,
        )
        cnpj_cpf_doador = None
        tipo_documento = None

    return {
        "ano_eleicao": receita.ano_eleicao,
        "candidato_sq_candidato": receita.sq_candidato,
        "candidato_nome": receita.nm_candidato,
        "cargo": receita.ds_cargo,
        "cnpj_cpf_doador": cnpj_cpf_doador,
        "tipo_documento_doador": tipo_documento,
        "nome_doador": receita.nome_doador_resolvido,
        "valor": receita.valor,
        "data_doacao": receita.data_doacao,
        "sq_receita_origem": receita.sq_receita,
        "descricao_receita": receita.descricao_receita,
    }


def _upsert_doacoes(session: Session, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    # Dedup defensivo pela chave de conflito — `ON CONFLICT` não permite que um
    # único comando afete a mesma linha duas vezes. Não esperado no recorte
    # atual (chave já verificada única ao vivo para Cascavel/Vereador/2024),
    # mas outras câmaras/UFs na Fase 2 não foram auditadas da mesma forma.
    deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        key = tuple(row[c] for c in CONFLICT_COLS)
        deduped[key] = row
    rows = list(deduped.values())

    table = DoacaoCampanhaTse.__table__
    update_cols = [c.name for c in table.columns if c.name not in ("id", *CONFLICT_COLS)]
    stmt = pg_insert(table).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=CONFLICT_COLS,
        set_={col: stmt.excluded[col] for col in update_cols},
    )
    session.execute(stmt)
    session.commit()
    return len(rows)


async def sync_doacoes_campanha(
    session: Session,
    *,
    ano: int,
    uf: str,
    cargo: str,
    municipio: str,
    cache_dir: Path,
) -> int:
    """Baixa (se preciso), filtra e sincroniza as doações de campanha do TSE.

    `cache_dir` é o diretório base de cache (ex.: `data/tse`) — o ZIP nacional
    fica em `<cache_dir>/<ano>/`, reusado entre chamadas com UFs diferentes;
    idem o CSV extraído por UF.
    """
    destino_dir = cache_dir / str(ano)
    zip_path = await baixar_zip_prestacao_contas(ano, destino_dir)
    csv_path = extrair_csv_receitas(zip_path, ano, uf, destino_dir=destino_dir)

    logger.info(
        "Filtrando doações: ano=%d uf=%s cargo=%r município=%r", ano, uf, cargo, municipio
    )
    receitas = filtrar_doacoes(csv_path, uf=uf, cargo=cargo, municipio=municipio)
    logger.info("%d doações encontradas no recorte.", len(receitas))

    rows = [_linha_para_row(r) for r in receitas]
    n = _upsert_doacoes(session, rows)
    logger.info("%d doações upsertadas em doacoes_campanha_tse.", n)
    return n
