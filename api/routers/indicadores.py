from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from api.deps import SessionDep
from api.pagination import CursorPage, CursorParamsDep, SortKey, keyset_paginate
from api.schemas import CoesaoOut, CompletudeOut, ProdutividadeOut
from db.indicators import (
    IdxCoesaoPartidaria,
    IdxCompletudeCamara,
    IdxProdutividadeParlamentar,
    recalcular_indicadores,
)
from db.models import CamaraMunicipal

router = APIRouter(prefix="/indicadores", tags=["indicadores"])

_SORT_COMPLETUDE = [
    SortKey(IdxCompletudeCamara.score, "desc", "decimal"),
    SortKey(IdxCompletudeCamara.id, "desc", "int"),
]
_SORT_PRODUTIVIDADE = [
    SortKey(IdxProdutividadeParlamentar.total_materias, "desc", "int"),
    SortKey(IdxProdutividadeParlamentar.id, "desc", "int"),
]
_SORT_COESAO = [
    SortKey(IdxCoesaoPartidaria.pct_coesao, "desc", "decimal"),
    SortKey(IdxCoesaoPartidaria.id, "desc", "int"),
]


@router.get(
    "/completude",
    response_model=CursorPage[CompletudeOut],
    summary="Completude por câmara (score decrescente, paginação por cursor)",
)
def listar_completude(
    params: CursorParamsDep,
    session: SessionDep,
    camara_id: int | None = Query(None, description="Filtra por câmara municipal"),
) -> CursorPage[CompletudeOut]:
    stmt = select(IdxCompletudeCamara)
    if camara_id is not None:
        stmt = stmt.where(IdxCompletudeCamara.camara_id == camara_id)
    return keyset_paginate(session, stmt, _SORT_COMPLETUDE, params)


@router.get(
    "/produtividade",
    response_model=CursorPage[ProdutividadeOut],
    summary="Produtividade por parlamentar (mais matérias primeiro, paginação por cursor)",
)
def listar_produtividade(
    params: CursorParamsDep,
    session: SessionDep,
    camara_id: int | None = Query(None, description="Filtra por câmara municipal"),
    parlamentar_id: int | None = Query(None, description="Filtra por parlamentar"),
    legislatura_id: int | None = Query(
        None,
        description=(
            "Filtra por legislatura. Omitir retorna as linhas de TODAS as "
            "legislaturas (uma por parlamentar por legislatura) — para a visão "
            "de uma legislatura só, informe o id ou use "
            "GET /camaras/{id}/parlamentares/indicadores."
        ),
    ),
) -> CursorPage[ProdutividadeOut]:
    stmt = select(IdxProdutividadeParlamentar).options(
        joinedload(IdxProdutividadeParlamentar.parlamentar)
    )
    if camara_id is not None:
        stmt = stmt.where(IdxProdutividadeParlamentar.camara_id == camara_id)
    if parlamentar_id is not None:
        stmt = stmt.where(IdxProdutividadeParlamentar.parlamentar_id == parlamentar_id)
    if legislatura_id is not None:
        stmt = stmt.where(IdxProdutividadeParlamentar.legislatura_id == legislatura_id)
    return keyset_paginate(session, stmt, _SORT_PRODUTIVIDADE, params)


@router.get(
    "/coesao",
    response_model=CursorPage[CoesaoOut],
    summary="Coesão partidária por parlamentar (mais coeso primeiro, paginação por cursor)",
)
def listar_coesao(
    params: CursorParamsDep,
    session: SessionDep,
    camara_id: int | None = Query(None, description="Filtra por câmara municipal"),
    parlamentar_id: int | None = Query(None, description="Filtra por parlamentar"),
    partido_id: int | None = Query(None, description="Filtra por partido de referência"),
    legislatura_id: int | None = Query(
        None,
        description=(
            "Filtra por legislatura. Omitir retorna as linhas de TODAS as "
            "legislaturas (uma por parlamentar por legislatura)."
        ),
    ),
) -> CursorPage[CoesaoOut]:
    stmt = select(IdxCoesaoPartidaria).options(
        joinedload(IdxCoesaoPartidaria.parlamentar),
        joinedload(IdxCoesaoPartidaria.partido),
    )
    if camara_id is not None:
        stmt = stmt.where(IdxCoesaoPartidaria.camara_id == camara_id)
    if parlamentar_id is not None:
        stmt = stmt.where(IdxCoesaoPartidaria.parlamentar_id == parlamentar_id)
    if partido_id is not None:
        stmt = stmt.where(IdxCoesaoPartidaria.partido_id == partido_id)
    if legislatura_id is not None:
        stmt = stmt.where(IdxCoesaoPartidaria.legislatura_id == legislatura_id)
    return keyset_paginate(session, stmt, _SORT_COESAO, params)


@router.post("/recalcular", tags=["indicadores"])
def recalcular(
    session: SessionDep, camara_id: int = Query(..., description="Câmara a recalcular")
) -> dict[str, int]:
    """Recalcula (materializa) os três indicadores de uma câmara.

    Trigger síncrono, adequado ao MVP (Fase 1, uma câmara). Em produção esta
    recomputação deve migrar para um job orquestrado (Dagster, Fase 2).
    """
    if session.get(CamaraMunicipal, camara_id) is None:
        raise HTTPException(status_code=404, detail="Câmara não encontrada")
    return recalcular_indicadores(session, camara_id)
