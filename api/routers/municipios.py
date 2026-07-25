from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from api.deps import SessionDep
from api.pagination import CursorPage, CursorParamsDep, SortKey, keyset_paginate
from api.schemas import MunicipioOut
from db.models import Municipio

router = APIRouter(prefix="/municipios", tags=["municípios"])

_SORT = [
    SortKey(Municipio.nome, "asc", "str"),
    SortKey(Municipio.id, "asc", "int"),
]


@router.get(
    "",
    response_model=CursorPage[MunicipioOut],
    summary="Lista municípios (ordem alfabética, paginação por cursor)",
)
def listar_municipios(params: CursorParamsDep, session: SessionDep) -> CursorPage[MunicipioOut]:
    stmt = select(Municipio)
    return keyset_paginate(session, stmt, _SORT, params)


@router.get("/{municipio_id}", response_model=MunicipioOut)
def obter_municipio(municipio_id: int, session: SessionDep) -> Municipio:
    municipio = session.get(Municipio, municipio_id)
    if municipio is None:
        raise HTTPException(status_code=404, detail="Município não encontrado")
    return municipio
