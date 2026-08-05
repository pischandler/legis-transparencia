from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import extract, select
from sqlalchemy.orm import contains_eager

from api.deps import SessionDep
from api.pagination import CursorPage, CursorParamsDep, SortKey, keyset_paginate
from api.schemas import (
    DoacaoCampanhaOut,
    FiliacaoOut,
    MandatoOut,
    MateriaOut,
    ParlamentarOut,
    VotoHistoricoOut,
)
from db.enriquecimento import DoacaoCampanhaTse
from db.models import (
    Autoria,
    FiliacaoPartidaria,
    Legislatura,
    Mandato,
    MateriaLegislativa,
    Parlamentar,
    Votacao,
    VotoNominal,
)

router = APIRouter(prefix="/parlamentares", tags=["parlamentares"])

_SORT_PARLAMENTARES = [
    SortKey(Parlamentar.nome_parlamentar, "asc", "str"),
    SortKey(Parlamentar.id, "asc", "int"),
]

_SORT_VOTOS = [
    SortKey(Votacao.data_hora, "desc", "datetime"),
    SortKey(VotoNominal.id, "desc", "int"),
]

_SORT_MATERIAS = [
    SortKey(MateriaLegislativa.ano, "desc", "int"),
    SortKey(MateriaLegislativa.numero, "desc", "int"),
    SortKey(MateriaLegislativa.id, "desc", "int"),
]

_SORT_MANDATOS = [
    SortKey(Legislatura.numero, "desc", "int"),
    SortKey(Mandato.id, "desc", "int"),
]

_SORT_FILIACOES = [
    SortKey(FiliacaoPartidaria.data, "desc", "date"),
    SortKey(FiliacaoPartidaria.id, "desc", "int"),
]

_SORT_DOACOES = [
    SortKey(DoacaoCampanhaTse.valor, "desc", "decimal"),
    SortKey(DoacaoCampanhaTse.id, "desc", "int"),
]


@router.get(
    "",
    response_model=CursorPage[ParlamentarOut],
    summary="Lista parlamentares (ordem alfabética, paginação por cursor)",
)
def listar_parlamentares(
    params: CursorParamsDep,
    session: SessionDep,
    camara_id: int | None = Query(None, description="Filtra por câmara municipal"),
    ativo: bool | None = Query(None, description="Filtra por mandato em curso"),
) -> CursorPage[ParlamentarOut]:
    stmt = select(Parlamentar)
    if camara_id is not None:
        stmt = stmt.where(Parlamentar.camara_id == camara_id)
    if ativo is not None:
        stmt = stmt.where(Parlamentar.ativo == ativo)
    return keyset_paginate(session, stmt, _SORT_PARLAMENTARES, params)


@router.get("/{parlamentar_id}", response_model=ParlamentarOut)
def obter_parlamentar(parlamentar_id: int, session: SessionDep) -> Parlamentar:
    parlamentar = session.get(Parlamentar, parlamentar_id)
    if parlamentar is None:
        raise HTTPException(status_code=404, detail="Parlamentar não encontrado")
    return parlamentar


@router.get(
    "/{parlamentar_id}/votos",
    response_model=CursorPage[VotoHistoricoOut],
    summary="Histórico de votos nominais (mais recentes primeiro, paginação por cursor)",
)
def historico_votos(
    parlamentar_id: int,
    params: CursorParamsDep,
    session: SessionDep,
    ano: int | None = Query(None, description="Filtra por ano da votação"),
) -> CursorPage[VotoHistoricoOut]:
    if session.get(Parlamentar, parlamentar_id) is None:
        raise HTTPException(status_code=404, detail="Parlamentar não encontrado")

    # join explícito (não joinedload) para poder filtrar/ordenar por Votacao.data_hora
    # com a mesma junção usada no carregamento antecipado (contains_eager evita
    # duplicar o join que o eager loading faria por conta própria).
    stmt = (
        select(VotoNominal)
        .join(VotoNominal.votacao)
        .join(Votacao.materia, isouter=True)
        .where(VotoNominal.parlamentar_id == parlamentar_id)
        .options(contains_eager(VotoNominal.votacao).contains_eager(Votacao.materia))
    )
    if ano is not None:
        stmt = stmt.where(extract("year", Votacao.data_hora) == ano)

    return keyset_paginate(session, stmt, _SORT_VOTOS, params)


@router.get(
    "/{parlamentar_id}/materias",
    response_model=CursorPage[MateriaOut],
    summary="Matérias propostas pelo parlamentar (mais recentes primeiro, paginação por cursor)",
)
def materias_propostas(
    parlamentar_id: int, params: CursorParamsDep, session: SessionDep
) -> CursorPage[MateriaOut]:
    if session.get(Parlamentar, parlamentar_id) is None:
        raise HTTPException(status_code=404, detail="Parlamentar não encontrado")

    stmt = (
        select(MateriaLegislativa)
        .join(Autoria, Autoria.materia_id == MateriaLegislativa.id)
        .where(Autoria.parlamentar_id == parlamentar_id)
    )
    return keyset_paginate(session, stmt, _SORT_MATERIAS, params)


@router.get(
    "/{parlamentar_id}/mandatos",
    response_model=CursorPage[MandatoOut],
    summary="Mandatos do parlamentar por legislatura, mais recente primeiro (paginação por cursor)",
)
def mandatos_parlamentar(
    parlamentar_id: int, params: CursorParamsDep, session: SessionDep
) -> CursorPage[MandatoOut]:
    """Expõe `condicao` (titular/suplente) por legislatura.

    Existe para que a interface identifique suplentes explicitamente: baixa
    presença de um suplente que só assumiu a cadeira esporadicamente é dado
    real, não falta do titular — sem essa informação, os dois casos ficam
    indistinguíveis no indicador de produtividade (RF04).
    """
    if session.get(Parlamentar, parlamentar_id) is None:
        raise HTTPException(status_code=404, detail="Parlamentar não encontrado")

    stmt = (
        select(Mandato)
        .join(Mandato.legislatura)
        .where(Mandato.parlamentar_id == parlamentar_id)
        .options(contains_eager(Mandato.legislatura))
    )
    return keyset_paginate(session, stmt, _SORT_MANDATOS, params)


@router.get(
    "/{parlamentar_id}/filiacoes",
    response_model=CursorPage[FiliacaoOut],
    summary="Histórico de filiações partidárias do parlamentar, mais recente primeiro (paginação por cursor)",
)
def filiacoes_parlamentar(
    parlamentar_id: int, params: CursorParamsDep, session: SessionDep
) -> CursorPage[FiliacaoOut]:
    """Trajetória de partidos do parlamentar ao longo do tempo.

    Parlamentares trocam de partido no meio do mandato (ver o conserto de
    coesão partidária no histórico do projeto) — este endpoint é a fonte para
    a interface mostrar essa trajetória em vez de um "partido atual" único.
    """
    if session.get(Parlamentar, parlamentar_id) is None:
        raise HTTPException(status_code=404, detail="Parlamentar não encontrado")

    stmt = (
        select(FiliacaoPartidaria)
        .outerjoin(FiliacaoPartidaria.partido)
        .where(FiliacaoPartidaria.parlamentar_id == parlamentar_id)
        .options(contains_eager(FiliacaoPartidaria.partido))
    )
    return keyset_paginate(session, stmt, _SORT_FILIACOES, params)


@router.get(
    "/{parlamentar_id}/doacoes",
    response_model=CursorPage[DoacaoCampanhaOut],
    summary="Doações de campanha (TSE) do parlamentar, maiores primeiro (paginação por cursor)",
)
def doacoes_parlamentar(
    parlamentar_id: int, params: CursorParamsDep, session: SessionDep
) -> CursorPage[DoacaoCampanhaOut]:
    """Doações de campanha atribuídas a este parlamentar.

    **Só retorna doações de vínculos confirmados por revisão humana.** TSE e
    SAPL não compartilham identificador, e o schema não guarda CPF de
    parlamentar, então a ligação é por nome — probabilística. O filtro
    `parlamentar_id == :id` é suficiente para garantir isso: essa coluna em
    `doacoes_campanha_tse` só é preenchida por `db.vinculos.confirmar_vinculo`,
    nunca pelo harvester nem pelo cálculo de similaridade. Sugestões
    `pendente`/`rejeitado` são invisíveis aqui por construção, não por um
    filtro adicional que alguém possa esquecer de aplicar.
    """
    if session.get(Parlamentar, parlamentar_id) is None:
        raise HTTPException(status_code=404, detail="Parlamentar não encontrado")

    stmt = select(DoacaoCampanhaTse).where(
        DoacaoCampanhaTse.parlamentar_id == parlamentar_id
    )
    return keyset_paginate(session, stmt, _SORT_DOACOES, params)
