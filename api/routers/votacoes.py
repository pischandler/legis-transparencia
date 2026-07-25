from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import extract, select

from api.deps import SessionDep
from api.pagination import CursorPage, CursorParamsDep, SortKey, keyset_paginate
from api.schemas import VotacaoOut
from db.models import SessaoPlenaria, Votacao, VotoNominal

router = APIRouter(prefix="/votacoes", tags=["votações"])

_SORT = [
    SortKey(Votacao.data_hora, "desc", "datetime"),
    SortKey(Votacao.id, "desc", "int"),
]


@router.get(
    "",
    response_model=CursorPage[VotacaoOut],
    summary="Lista votações (mais recentes primeiro, paginação por cursor)",
)
def listar_votacoes(
    params: CursorParamsDep,
    session: SessionDep,
    materia_id: int | None = Query(None, description="Filtra pela matéria votada"),
    parlamentar_id: int | None = Query(None, description="Filtra por parlamentar que votou"),
    camara_id: int | None = Query(None, description="Filtra por câmara municipal"),
    ano: int | None = Query(None, description="Filtra por ano da votação"),
) -> CursorPage[VotacaoOut]:
    stmt = select(Votacao)

    if materia_id is not None:
        stmt = stmt.where(Votacao.materia_id == materia_id)
    if ano is not None:
        stmt = stmt.where(extract("year", Votacao.data_hora) == ano)
    if camara_id is not None:
        stmt = stmt.join(SessaoPlenaria, Votacao.sessao_id == SessaoPlenaria.id).where(
            SessaoPlenaria.camara_id == camara_id
        )
    if parlamentar_id is not None:
        stmt = stmt.where(
            Votacao.id.in_(
                select(VotoNominal.votacao_id).where(
                    VotoNominal.parlamentar_id == parlamentar_id
                )
            )
        )

    return keyset_paginate(session, stmt, _SORT, params)


@router.get("/{votacao_id}", response_model=VotacaoOut)
def obter_votacao(votacao_id: int, session: SessionDep) -> Votacao:
    votacao = session.get(Votacao, votacao_id)
    if votacao is None:
        raise HTTPException(status_code=404, detail="Votação não encontrada")
    return votacao
