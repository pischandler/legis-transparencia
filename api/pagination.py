"""Paginação por cursor (keyset/seek pagination), usada por todos os endpoints
de listagem da API.

**Por que cursor em vez de offset/`page`:** `OFFSET` fica caro conforme a
página avança — o banco ainda precisa varrer e descartar todas as linhas
puladas — e não é estável se linhas forem inseridas/removidas entre duas
chamadas. Cursor pagination usa a posição do último item visto (codificada de
forma opaca) para buscar, via `WHERE`, exatamente "a próxima leva de linhas
depois desse ponto" — o que usa os índices normalmente e não degrada com a
profundidade da página. Funciona igualmente bem em tabelas pequenas
(`municipios`) e nas maiores da base (`materias_legislativas`,
`votos_nominais`), então é o padrão único adotado em toda a API, mesmo nos
endpoints que hoje têm poucas linhas.

**Contrato da API** (repetido na descrição de cada endpoint, visível em `/docs`):
- Requisição: `?cursor=<opaco>&limit=<N>`. Omitir `cursor` pede a primeira página.
- Resposta: `{"items": [...], "next_cursor": "<opaco>" | null, "has_more": bool}`.
  Repasse `next_cursor` como `cursor` na chamada seguinte; `null`/`has_more=false`
  significa que não há mais itens.
- **Só pagina para frente** — sem "página anterior", sem número de página, sem
  contagem total de itens. É o trade-off deliberado da paginação por cursor
  (ver discussão no histórico do projeto). Se o cliente precisa de contagem,
  deve restringir via filtros.
- O cursor é opaco: seu formato interno (hoje, um JSON com os valores das
  colunas de ordenação, em base64) pode mudar entre versões da API. Clientes
  não devem construir ou interpretar cursores manualmente — apenas repassar o
  que a API devolveu.
"""

from __future__ import annotations

import base64
import datetime
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Generic, Literal, TypeVar

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, Select, and_, or_
from sqlalchemy.orm import Session

T = TypeVar("T")

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

CursorValueType = Literal["str", "int", "decimal", "datetime", "date", "bool"]


@dataclass(frozen=True)
class SortKey:
    """Uma coluna do critério de ordenação/cursor, na ordem em que compõem o
    cursor.

    A **última** chave passada a `keyset_paginate` precisa ser uma coluna
    `NOT NULL` e única (tipicamente a chave primária): ela garante uma ordem
    total e serve de desempate final, sem o qual o cursor não consegue avançar
    de forma determinística quando há empates nas colunas anteriores.
    """

    column: ColumnElement
    direction: Literal["asc", "desc"]
    type_: CursorValueType


class CursorParams:
    """Dependência FastAPI: injeta `cursor`/`limit` como query params."""

    def __init__(
        self,
        cursor: str | None = Query(
            None,
            description=(
                "Cursor opaco recebido como `next_cursor` na resposta anterior. "
                "Omitir para pedir a primeira página."
            ),
        ),
        limit: int = Query(
            DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description="Itens por página"
        ),
    ) -> None:
        self.cursor = cursor
        self.limit = limit


CursorParamsDep = Annotated[CursorParams, Depends()]


class CursorPage(BaseModel, Generic[T]):
    items: list[T]
    next_cursor: str | None = Field(
        default=None,
        description=(
            "Repasse como `cursor` na próxima chamada para buscar a página "
            "seguinte; `null` quando não há mais itens."
        ),
    )
    has_more: bool = Field(
        description="Equivalente a `next_cursor is not None` — atalho para o cliente."
    )


def _serialize_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime.datetime | datetime.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _deserialize_value(raw: Any, type_: CursorValueType) -> Any:
    if raw is None:
        return None
    if type_ == "datetime":
        return datetime.datetime.fromisoformat(raw)
    if type_ == "date":
        return datetime.date.fromisoformat(raw)
    if type_ == "decimal":
        return Decimal(raw)
    return raw


def _encode_cursor(values: list[Any]) -> str:
    raw = json.dumps({"v": [_serialize_value(v) for v in values]}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _decode_cursor(cursor: str, keys: list[SortKey]) -> list[Any]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        raw_values = payload["v"]
        if len(raw_values) != len(keys):
            raise ValueError("tamanho do cursor incompatível com o critério de ordenação")
        return [_deserialize_value(v, k.type_) for v, k in zip(raw_values, keys, strict=True)]
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail="cursor inválido") from exc


def _after_clause(keys: list[SortKey], cursor_values: list[Any]) -> ColumnElement:
    """Predicado "estritamente depois do cursor" (técnica seek/keyset).

    Usa NULLS LAST em ambas as direções, para previsibilidade — o Postgres por
    padrão usa NULLS FIRST em `DESC`, o que costuma surpreender quem consome a
    API. Construído como OR-de-ANDs: para cada posição i, "empatado em todas as
    colunas antes de i E estritamente depois do cursor na coluna i".
    """
    terms: list[ColumnElement] = []
    equalities: list[ColumnElement] = []
    for key, cv in zip(keys, cursor_values, strict=True):
        col = key.column
        if cv is None:
            # NULL é sempre o último valor (NULLS LAST): nada "vem depois" dele
            # nesta coluna isoladamente — o avanço fica para uma chave seguinte;
            # aqui só registramos o empate como prefixo para as próximas.
            equalities.append(col.is_(None))
            continue
        strictly_after = col < cv if key.direction == "desc" else col > cv
        terms.append(and_(*equalities, or_(strictly_after, col.is_(None))))
        equalities = [*equalities, col == cv]
    return or_(*terms)


def keyset_paginate(
    session: Session, stmt: Select, keys: list[SortKey], params: CursorParams
) -> CursorPage:
    """Executa `stmt` com paginação por cursor segundo `keys`.

    `stmt` deve ser um `select(...)` já filtrado, **sem** `.order_by()` nem
    `.limit()` prévios — esta função aplica os dois, na ordem definida por
    `keys` (ver `SortKey` sobre a exigência da última chave).
    """
    if params.cursor is not None:
        cursor_values = _decode_cursor(params.cursor, keys)
        stmt = stmt.where(_after_clause(keys, cursor_values))

    order_cols = [
        k.column.desc().nulls_last() if k.direction == "desc" else k.column.asc().nulls_last()
        for k in keys
    ]
    stmt = (
        stmt.order_by(*order_cols)
        .add_columns(*(k.column for k in keys))
        .limit(params.limit + 1)
    )

    fetched = session.execute(stmt).unique().all()
    has_more = len(fetched) > params.limit
    page_rows = fetched[: params.limit]
    items = [row[0] for row in page_rows]

    next_cursor = None
    if has_more and page_rows:
        next_cursor = _encode_cursor(list(page_rows[-1][1:]))

    return CursorPage(items=items, next_cursor=next_cursor, has_more=has_more)
