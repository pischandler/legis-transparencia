"""Sincronização de sanções (CEIS/CNEP) para `sancoes_ceis_cnep`, e o cross-match
por CNPJ contra os doadores de campanha (`empresas_cnpj`).

Consulta, por CNPJ, os dois cadastros (CEIS e CNEP) da API do Portal da
Transparência para cada CNPJ já presente em `empresas_cnpj` — hoje, os 42
doadores de campanha de Cascavel identificados por CNPJ (ver
`harvester/receita/sync.py`). Deliberadamente **não** baixa a base nacional
completa de CEIS/CNEP (dezenas de milhares de empresas sancionadas) — seria
overkill para o objetivo real desta tarefa, que é cruzar com um conjunto
específico e pequeno de CNPJs já conhecidos, exatamente como
`harvester/receita/sync.py` já faz para os dados cadastrais dos mesmos CNPJs.

Reusa `empresas_cnpj` (em vez de repetir o filtro de CPF-hasheado/doador-não-
identificado sobre `doacoes_campanha_tse`, já resolvido em
`harvester/receita/sync.py::_cnpjs_pendentes`) como a lista de CNPJs-alvo —
qualquer CNPJ que já tenha sido considerado "doador de campanha identificado
por CNPJ" o suficiente para ganhar uma linha em `empresas_cnpj` é candidato ao
cross-match desta tarefa.

Requer `PORTAL_TRANSPARENCIA_API_KEY` (ver `.env.example` e a docstring de
`harvester/ceis_cnep/client.py` sobre a exigência do header `chave-api-dados`
e a ausência de uma chave válida neste ambiente de desenvolvimento). Sem uma
chave configurada, `sync_sancoes` levanta `ChaveApiNaoConfigurada` antes de
fazer qualquer requisição — falha cedo e clara, em vez de deixar a ausência de
chave virar 42 × 2 erros HTTP individuais no lote.

Uso:
    from db.session import SessionLocal
    from harvester.ceis_cnep.sync import sync_sancoes, cruzar_sancoes_doadores

    with SessionLocal() as session:
        resultado = await sync_sancoes(session)
        matches = cruzar_sancoes_doadores(session)
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from db.enriquecimento import EmpresaCnpj, SancaoCeisCnep
from harvester.ceis_cnep.client import (
    BASE_URL_PADRAO,
    CADASTROS,
    Cadastro,
    ErroConsultaSancoes,
    RateLimitExcedido,
    SancaoDTO,
    eh_pessoa_juridica,
    fetch_sancoes_cnpj,
    normalizar_cnpj,
    parse_data_sancao,
)

logger = logging.getLogger(__name__)

ENV_VAR_API_KEY = "PORTAL_TRANSPARENCIA_API_KEY"

# Delay entre requisições — mesmo racional de `harvester/receita/sync.py`: não
# martela uma API pública com um volume de requisições que não justifica
# concorrência (42 CNPJs × 2 cadastros = 84 consultas, no pior caso).
DELAY_ENTRE_REQUISICOES_SEGUNDOS = 1.0


class ChaveApiNaoConfigurada(Exception):
    """`PORTAL_TRANSPARENCIA_API_KEY` não definida — nem no `.env` nem passada
    explicitamente. Levantada ANTES de qualquer requisição HTTP (ver docstring do
    módulo)."""

    def __init__(self):
        super().__init__(
            f"{ENV_VAR_API_KEY} não configurada. Cadastre uma chave em "
            "https://api.portaldatransparencia.gov.br/ e defina a variável no "
            ".env (ver .env.example)."
        )


@dataclass
class ResultadoSyncSancoes:
    """Contagens de uma execução de `sync_sancoes` — nunca só o total (mesmo padrão
    de `ResultadoSyncEmpresasCnpj`, `harvester/receita/sync.py`)."""

    inseridos: int = 0
    atualizados: int = 0
    # (cnpj, cadastro, motivo) — uma falha individual (429 persistente, timeout,
    # HTTP inesperado) nunca aborta o lote inteiro.
    falhados: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def total_falhados(self) -> int:
        return len(self.falhados)


def _cnpjs_alvo(session: Session) -> list[str]:
    """CNPJs a checar em CEIS/CNEP — todo `empresas_cnpj.cnpj` (ver docstring do
    módulo sobre por que esta é a lista certa, e não a base nacional completa)."""
    return list(session.scalars(select(EmpresaCnpj.cnpj)))


def _fundamentacao_texto(sancao: SancaoDTO) -> str | None:
    """Concatena a lista `fundamentacao` (ver docstring de
    `db.enriquecimento.SancaoCeisCnep.fundamentacao_legal`)."""
    partes = [
        f"{item.codigo} - {item.descricao}" if item.codigo else (item.descricao or "")
        for item in sancao.fundamentacao
        if item.codigo or item.descricao
    ]
    return "; ".join(p for p in partes if p) or None


def _sancao_para_row(sancao: SancaoDTO, cadastro: Cadastro, cnpj_consultado: str) -> dict[str, object] | None:
    """Traduz `SancaoDTO` para o schema de `sancoes_ceis_cnep`. Retorna `None` se o
    sancionado não é pessoa jurídica (defensivo — não deveria acontecer numa consulta
    já filtrada por `codigoSancionado=<cnpj>`, mas `eh_pessoa_juridica` é a mesma
    checagem usada onde importa, então reusar aqui custa nada e fecha a garantia de
    que `cnpj` nunca fica NULL nesta tabela — ver docstring do modelo)."""
    if not eh_pessoa_juridica(sancao):
        logger.warning(
            "%s/%s: sanção id=%d retornada para um CNPJ não é de pessoa jurídica "
            "(pessoa.tipo=%r) — descartada.",
            cadastro,
            cnpj_consultado,
            sancao.id,
            sancao.pessoa.tipo if sancao.pessoa else None,
        )
        return None

    cnpj = (
        normalizar_cnpj(sancao.pessoa.cnpjFormatado)
        if sancao.pessoa and sancao.pessoa.cnpjFormatado
        else cnpj_consultado
    )
    razao_social = None
    if sancao.pessoa:
        razao_social = sancao.pessoa.razaoSocialReceita or None
    if not razao_social and sancao.sancionado:
        razao_social = sancao.sancionado.nome

    return {
        "cadastro": cadastro.upper(),
        "id_origem": sancao.id,
        "cnpj": cnpj,
        "razao_social": razao_social,
        "tipo_sancao": sancao.tipoSancao.descricaoResumida if sancao.tipoSancao else None,
        "orgao_sancionador": sancao.orgaoSancionador.nome if sancao.orgaoSancionador else None,
        "data_inicio": parse_data_sancao(sancao.dataInicioSancao),
        "data_fim": parse_data_sancao(sancao.dataFimSancao),
        "fundamentacao_legal": _fundamentacao_texto(sancao),
    }


def _upsert_sancao(session: Session, row: dict[str, object]) -> bool:
    """Upsert de uma linha em `sancoes_ceis_cnep`, por `(cadastro, id_origem)` (ver
    docstring de `db.enriquecimento.SancaoCeisCnep` sobre a escolha dessa chave
    natural). Retorna `True` se era inserção."""
    table = SancaoCeisCnep.__table__
    existia = (
        session.execute(
            select(SancaoCeisCnep.id).where(
                SancaoCeisCnep.cadastro == row["cadastro"],
                SancaoCeisCnep.id_origem == row["id_origem"],
            )
        ).first()
        is not None
    )
    stmt = pg_insert(table).values(row)
    update_cols = [
        c.name
        for c in table.columns
        if c.name not in ("id", "cadastro", "id_origem", "atualizado_em")
    ]
    stmt = stmt.on_conflict_do_update(
        index_elements=["cadastro", "id_origem"],
        set_={col: stmt.excluded[col] for col in update_cols},
    )
    session.execute(stmt)
    session.commit()
    return not existia


async def sync_sancoes(
    session: Session,
    *,
    api_key: str | None = None,
    base_url: str = BASE_URL_PADRAO,
    delay_segundos: float = DELAY_ENTRE_REQUISICOES_SEGUNDOS,
    http_client: httpx.AsyncClient | None = None,
) -> ResultadoSyncSancoes:
    """Sincroniza `sancoes_ceis_cnep` a partir dos CNPJs de `empresas_cnpj`, para os
    dois cadastros (CEIS e CNEP).

    `api_key`: se omitido, lê `PORTAL_TRANSPARENCIA_API_KEY` do ambiente. Levanta
    `ChaveApiNaoConfigurada` de imediato (sem nenhuma requisição HTTP) se nenhuma das
    duas estiver disponível — ver docstring do módulo. Uma falha por CNPJ/cadastro
    (429 persistente, timeout, HTTP inesperado) é registrada em
    `ResultadoSyncSancoes.falhados` e não aborta o lote; já `ChaveApiAusenteOuInvalida`
    (401 — chave configurada mas rejeitada pela fonte) aborta o lote inteiro, porque
    não é um problema pontual de um CNPJ, é a credencial inteira que está errada.
    """
    resolved_api_key = api_key or os.environ.get(ENV_VAR_API_KEY)
    if not resolved_api_key:
        raise ChaveApiNaoConfigurada()

    cnpjs = _cnpjs_alvo(session)
    resultado = ResultadoSyncSancoes()
    if not cnpjs:
        logger.info("Nenhum CNPJ em empresas_cnpj para checar em CEIS/CNEP.")
        return resultado

    logger.info(
        "%d CNPJ(s) a checar em CEIS/CNEP (%s) com %s.",
        len(cnpjs),
        "/".join(CADASTROS),
        base_url,
    )

    close_client = http_client is None
    client = http_client or httpx.AsyncClient()
    try:
        consultas = [(cnpj, cadastro) for cnpj in cnpjs for cadastro in CADASTROS]
        for i, (cnpj, cadastro) in enumerate(consultas):
            try:
                sancoes = await fetch_sancoes_cnpj(
                    client, cnpj, cadastro, api_key=resolved_api_key, base_url=base_url
                )
            except RateLimitExcedido as e:
                logger.error("%s/%s: %s", cadastro, cnpj, e)
                resultado.falhados.append((cnpj, cadastro, str(e)))
            except ErroConsultaSancoes as e:
                logger.error("%s/%s: falha na consulta: %s", cadastro, cnpj, e)
                resultado.falhados.append((cnpj, cadastro, str(e)))
            else:
                for sancao in sancoes:
                    row = _sancao_para_row(sancao, cadastro, cnpj)
                    if row is None:
                        continue
                    inseriu = _upsert_sancao(session, row)
                    if inseriu:
                        resultado.inseridos += 1
                    else:
                        resultado.atualizados += 1

            if i < len(consultas) - 1:
                await asyncio.sleep(delay_segundos)
    finally:
        # Cobre tanto o caminho normal quanto `ChaveApiAusenteOuInvalida` (401 —
        # chave configurada mas rejeitada pela fonte, não capturada acima de
        # propósito: não é um problema pontual de um CNPJ, é a credencial inteira,
        # então propaga e aborta o lote inteiro — ver docstring da função).
        if close_client:
            await client.aclose()

    logger.info(
        "Sincronização CEIS/CNEP concluída: %d inseridos, %d atualizados, %d falhados.",
        resultado.inseridos,
        resultado.atualizados,
        resultado.total_falhados,
    )
    return resultado


@dataclass
class MatchSancaoDoador:
    """Uma linha do cross-match entre `sancoes_ceis_cnep` e `empresas_cnpj` — o
    entregável principal desta tarefa. Todos os campos vêm direto das duas tabelas
    (nenhum é derivado/calculado), para que o resultado seja auditável só de olhar
    as duas fontes."""

    cnpj: str
    razao_social_receita: str | None
    razao_social_sancao: str | None
    cadastro: str
    tipo_sancao: str | None
    orgao_sancionador: str | None
    data_inicio: object
    data_fim: object
    fundamentacao_legal: str | None


def cruzar_sancoes_doadores(session: Session) -> list[MatchSancaoDoador]:
    """Cross-match por CNPJ EXATO entre `sancoes_ceis_cnep` e `empresas_cnpj` (os
    doadores de campanha identificados por CNPJ) — join declarativo em SQL, não em
    pandas (CLAUDE.md: "Cruzamentos por chave exata... são feitos em SQL
    declarativo"). `cnpj` já está normalizado em 14 dígitos sem máscara nas duas
    tabelas, então o join é uma igualdade direta, sem normalização adicional.

    Retorna uma linha por SANÇÃO batida (não uma por empresa) — uma empresa com duas
    sanções aparece duas vezes, de propósito: cada sanção é um fato distinto que o
    usuário precisa ver, não um resumo que esconde quantas são.
    """
    stmt = (
        select(SancaoCeisCnep, EmpresaCnpj.razao_social)
        .join(EmpresaCnpj, EmpresaCnpj.cnpj == SancaoCeisCnep.cnpj)
        .order_by(SancaoCeisCnep.cnpj, SancaoCeisCnep.cadastro, SancaoCeisCnep.id_origem)
    )
    linhas = session.execute(stmt).all()
    return [
        MatchSancaoDoador(
            cnpj=sancao.cnpj,
            razao_social_receita=razao_social_receita,
            razao_social_sancao=sancao.razao_social,
            cadastro=sancao.cadastro,
            tipo_sancao=sancao.tipo_sancao,
            orgao_sancionador=sancao.orgao_sancionador,
            data_inicio=sancao.data_inicio,
            data_fim=sancao.data_fim,
            fundamentacao_legal=sancao.fundamentacao_legal,
        )
        for sancao, razao_social_receita in linhas
    ]
