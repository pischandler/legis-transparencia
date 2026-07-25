from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from api.deps import SessionDep
from api.pagination import CursorPage, CursorParamsDep, SortKey, keyset_paginate
from api.schemas import MateriaOut
from db.models import MateriaLegislativa

router = APIRouter(prefix="/materias", tags=["matérias"])

_SORT = [
    SortKey(MateriaLegislativa.ano, "desc", "int"),
    SortKey(MateriaLegislativa.numero, "desc", "int"),
    SortKey(MateriaLegislativa.id, "desc", "int"),
]


@router.get(
    "",
    response_model=CursorPage[MateriaOut],
    summary="Lista matérias (mais recentes primeiro, paginação por cursor)",
)
def listar_materias(
    params: CursorParamsDep,
    session: SessionDep,
    camara_id: int | None = Query(None, description="Filtra por câmara municipal"),
    ano: int | None = Query(None, description="Filtra por ano de apresentação"),
    tipo: str | None = Query(None, description="Filtra por tipo (busca parcial)"),
) -> CursorPage[MateriaOut]:
    stmt = select(MateriaLegislativa)
    if camara_id is not None:
        stmt = stmt.where(MateriaLegislativa.camara_id == camara_id)
    if ano is not None:
        stmt = stmt.where(MateriaLegislativa.ano == ano)
    if tipo is not None:
        stmt = stmt.where(MateriaLegislativa.tipo.ilike(f"%{tipo}%"))
    return keyset_paginate(session, stmt, _SORT, params)


@router.get("/{materia_id}", response_model=MateriaOut)
def obter_materia(materia_id: int, session: SessionDep) -> MateriaLegislativa:
    materia = session.get(MateriaLegislativa, materia_id)
    if materia is None:
        raise HTTPException(status_code=404, detail="Matéria não encontrada")
    return materia
