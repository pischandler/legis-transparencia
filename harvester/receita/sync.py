"""Sincronização de dados cadastrais de CNPJ para `empresas_cnpj`.

Popula `empresas_cnpj` a partir dos CNPJs já presentes em
`doacoes_campanha_tse.cnpj_cpf_doador` (`tipo_documento_doador='CNPJ'` — CPFs
ficam de fora por construção: estão hasheados em `doacoes_campanha_tse`, ver
`db/privacy.py`, e este módulo nunca os consulta). Upsert idempotente por
`cnpj` (chave primária de `EmpresaCnpj`).

Deliberadamente **não importa nada de `harvester.receita.client` além da
função/exceções de consulta e do schema de resposta** — a lógica de "quais
CNPJs sincronizar" e "como fazer upsert" não depende do formato específico da
fonte (minha-receita hoje; dump nacional da Receita na Fase 2, se o volume
justificar). Trocar de fonte é trocar `client.py`; este módulo não muda
(TASK.md, TAREFA 2: "Deixe preparado pra reuso").

Não dispara requisições em paralelo: a fonte é uma API pública gratuita, e o
volume atual (dezenas de CNPJs distintos) não justifica o risco de sobrecarregá-
la. `DELAY_ENTRE_REQUISICOES_SEGUNDOS` intercala um delay fixo entre consultas
sequenciais.

    from db.session import SessionLocal
    from harvester.receita.sync import sync_empresas_cnpj

    with SessionLocal() as session:
        resultado = await sync_empresas_cnpj(session)
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from dataclasses import dataclass, field

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from db.enriquecimento import DoacaoCampanhaTse, EmpresaCnpj
from harvester.receita.client import (
    BASE_URL_PADRAO,
    CnpjNaoEncontrado,
    EmpresaReceita,
    ErroConsultaCnpj,
    RateLimitExcedido,
    consultar_cnpj,
)

logger = logging.getLogger(__name__)

# Não martela a API pública entre uma consulta e outra do mesmo lote (TASK.md,
# TAREFA 2: "Concorrência baixa e delay entre requisições. Não dispare 2.371
# requisições em paralelo.").
DELAY_ENTRE_REQUISICOES_SEGUNDOS = 1.0

# CNPJs sincronizados há menos que isso não são reconsultados — não sobrecarrega
# uma API pública gratuita com dados que raramente mudam (cadastro de CNPJ é
# estável na escala de semanas/meses, não de execuções de harvester).
IDADE_MAXIMA_SEM_RESYNC = datetime.timedelta(days=30)

TIPO_DOCUMENTO_CNPJ = "CNPJ"


@dataclass
class ResultadoSyncEmpresasCnpj:
    """Contagens de uma execução de `sync_empresas_cnpj` — nunca só o total.

    Auditável por construção (CLAUDE.md): `falhados` guarda o CNPJ e o motivo
    de cada falha individual, não só a contagem, para que uma falha não vire
    um número mudo numa execução de milhares de CNPJs.
    """

    inseridos: int = 0
    atualizados: int = 0
    pulados_recentes: int = 0
    nao_encontrados: list[str] = field(default_factory=list)
    falhados: list[tuple[str, str]] = field(default_factory=list)

    @property
    def total_consultado(self) -> int:
        return (
            self.inseridos
            + self.atualizados
            + len(self.nao_encontrados)
            + len(self.falhados)
        )


def _cnpjs_pendentes(session: Session, *, forcar: bool = False) -> list[str]:
    """CNPJs distintos de `doacoes_campanha_tse` a (re)sincronizar.

    Só considera `tipo_documento_doador='CNPJ'` — a coluna
    `cnpj_cpf_doador` também guarda CPF hasheado (`tipo_documento_doador='CPF'`)
    e o sentinela de doador não identificado (`NULL`), nenhum dos dois um CNPJ
    consultável nesta fonte. Sem esse filtro, tentaríamos consultar um hash
    SHA-256 de 64 caracteres como se fosse CNPJ.

    Com `forcar=False` (padrão), pula CNPJs já em `empresas_cnpj` com
    `atualizado_em` dentro de `IDADE_MAXIMA_SEM_RESYNC`.
    """
    todos = list(
        session.scalars(
            select(DoacaoCampanhaTse.cnpj_cpf_doador)
            .where(DoacaoCampanhaTse.tipo_documento_doador == TIPO_DOCUMENTO_CNPJ)
            .where(DoacaoCampanhaTse.cnpj_cpf_doador.is_not(None))
            .distinct()
        )
    )
    if forcar:
        return todos

    limite = datetime.datetime.now(tz=datetime.UTC).replace(tzinfo=None) - (
        IDADE_MAXIMA_SEM_RESYNC
    )
    recentes = set(
        session.scalars(
            select(EmpresaCnpj.cnpj).where(EmpresaCnpj.atualizado_em >= limite)
        )
    )
    return [cnpj for cnpj in todos if cnpj not in recentes]


def _empresa_para_row(empresa: EmpresaReceita) -> dict[str, object]:
    return {
        "cnpj": empresa.cnpj,
        "razao_social": empresa.razao_social,
        "nome_fantasia": empresa.nome_fantasia,
        "cnae_principal": empresa.cnae_fiscal,
        "situacao_cadastral": empresa.situacao_cadastral,
        "data_abertura": empresa.data_abertura,
    }


def _upsert_empresa(session: Session, row: dict[str, object]) -> bool:
    """Upsert de uma linha em `empresas_cnpj`. Retorna `True` se era inserção."""
    table = EmpresaCnpj.__table__
    existia = session.get(EmpresaCnpj, row["cnpj"]) is not None
    stmt = pg_insert(table).values(row)
    update_cols = [c.name for c in table.columns if c.name not in ("cnpj", "atualizado_em")]
    stmt = stmt.on_conflict_do_update(
        index_elements=["cnpj"],
        set_={col: stmt.excluded[col] for col in update_cols},
    )
    session.execute(stmt)
    session.commit()
    return not existia


async def sync_empresas_cnpj(
    session: Session,
    *,
    base_url: str = BASE_URL_PADRAO,
    forcar: bool = False,
    delay_segundos: float = DELAY_ENTRE_REQUISICOES_SEGUNDOS,
    http_client: httpx.AsyncClient | None = None,
) -> ResultadoSyncEmpresasCnpj:
    """Sincroniza `empresas_cnpj` a partir dos CNPJs de `doacoes_campanha_tse`.

    Sequencial (não concorrente) e com delay entre requisições — ver docstring
    do módulo. Uma falha individual (404, 429 persistente, timeout) nunca
    aborta o lote: é registrada em `ResultadoSyncEmpresasCnpj` e a sincronização
    segue para o próximo CNPJ.
    """
    cnpjs = _cnpjs_pendentes(session, forcar=forcar)
    resultado = ResultadoSyncEmpresasCnpj()

    ja_sincronizados = 0
    if not forcar:
        total_doadores = len(
            set(
                session.scalars(
                    select(DoacaoCampanhaTse.cnpj_cpf_doador)
                    .where(DoacaoCampanhaTse.tipo_documento_doador == TIPO_DOCUMENTO_CNPJ)
                    .where(DoacaoCampanhaTse.cnpj_cpf_doador.is_not(None))
                    .distinct()
                )
            )
        )
        ja_sincronizados = total_doadores - len(cnpjs)
    resultado.pulados_recentes = ja_sincronizados

    if not cnpjs:
        logger.info("Nenhum CNPJ pendente de sincronização.")
        return resultado

    logger.info("%d CNPJ(s) a sincronizar com %s.", len(cnpjs), base_url)

    close_client = http_client is None
    client = http_client or httpx.AsyncClient()
    try:
        for i, cnpj in enumerate(cnpjs):
            try:
                empresa = await consultar_cnpj(client, cnpj, base_url=base_url)
            except CnpjNaoEncontrado:
                logger.warning("CNPJ %s não encontrado na fonte.", cnpj)
                resultado.nao_encontrados.append(cnpj)
            except RateLimitExcedido as e:
                logger.error("CNPJ %s: %s", cnpj, e)
                resultado.falhados.append((cnpj, str(e)))
            except ErroConsultaCnpj as e:
                logger.error("CNPJ %s: falha na consulta: %s", cnpj, e)
                resultado.falhados.append((cnpj, str(e)))
            else:
                inseriu = _upsert_empresa(session, _empresa_para_row(empresa))
                if inseriu:
                    resultado.inseridos += 1
                else:
                    resultado.atualizados += 1

            if i < len(cnpjs) - 1:
                await asyncio.sleep(delay_segundos)
    finally:
        if close_client:
            await client.aclose()

    logger.info(
        "Sincronização concluída: %d inseridos, %d atualizados, %d pulados "
        "(recentes), %d não encontrados, %d falhados.",
        resultado.inseridos,
        resultado.atualizados,
        resultado.pulados_recentes,
        len(resultado.nao_encontrados),
        len(resultado.falhados),
    )
    return resultado


async def sync_cnpj_avulso(
    session: Session,
    cnpj: str,
    *,
    base_url: str = BASE_URL_PADRAO,
    http_client: httpx.AsyncClient | None = None,
) -> EmpresaCnpj:
    """Consulta e sincroniza um único CNPJ, fora do lote de doadores.

    Usado pela flag `--cnpj` de `scripts/sync_receita_cnpj.py` para inspeção
    pontual (ex.: debug de um CNPJ específico), sem depender de ele já constar
    em `doacoes_campanha_tse`.
    """
    close_client = http_client is None
    client = http_client or httpx.AsyncClient()
    try:
        empresa = await consultar_cnpj(client, cnpj, base_url=base_url)
    finally:
        if close_client:
            await client.aclose()

    _upsert_empresa(session, _empresa_para_row(empresa))
    resultado = session.get(EmpresaCnpj, cnpj)
    assert resultado is not None
    return resultado
