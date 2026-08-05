from __future__ import annotations

import datetime

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import and_, select, text
from sqlalchemy.orm import joinedload

from api.deps import SessionDep
from api.pagination import CursorPage, CursorParamsDep, SortKey, keyset_paginate
from api.schemas import (
    AlertaTetoOut,
    CamaraOut,
    LegislaturaOut,
    MateriasDistribuicaoOut,
    ParlamentarIndicadoresOut,
)
from db.indicators import (
    AlertaTetoConstitucional,
    IdxCoesaoPartidaria,
    IdxProdutividadeParlamentar,
    legislatura_atual,
)
from db.models import (
    CamaraMunicipal,
    FiliacaoPartidaria,
    Legislatura,
    Mandato,
    Municipio,
    Parlamentar,
    Partido,
)

router = APIRouter(prefix="/camaras", tags=["câmaras"])

_SORT = [
    SortKey(Municipio.nome, "asc", "str"),
    SortKey(CamaraMunicipal.id, "asc", "int"),
]

_SORT_PARLAMENTARES = [
    SortKey(Parlamentar.nome_parlamentar, "asc", "str"),
    SortKey(Parlamentar.id, "asc", "int"),
]


@router.get(
    "",
    response_model=CursorPage[CamaraOut],
    summary="Lista câmaras municipais cadastradas",
)
def listar_camaras(params: CursorParamsDep, session: SessionDep) -> CursorPage[CamaraOut]:
    stmt = (
        select(CamaraMunicipal)
        .join(CamaraMunicipal.municipio)
        .options(joinedload(CamaraMunicipal.municipio))
    )
    return keyset_paginate(session, stmt, _SORT, params)


def _legislaturas_da_camara(session: SessionDep, camara_id: int) -> list[Legislatura]:
    return list(
        session.scalars(
            select(Legislatura)
            .where(Legislatura.camara_id == camara_id)
            .order_by(Legislatura.numero.desc())
        )
    )


def _partido_por_parlamentar(
    session: SessionDep, ids: list[int], as_of: datetime.date
) -> dict[int, str]:
    """Resolve o partido "de exibição" de cada parlamentar pela filiação, não
    pela coesão partidária.

    `IdxCoesaoPartidaria.partido_id` só existe quando o parlamentar tem votos
    nominais registrados (e resolvidos por data) — um parlamentar sem nenhum
    voto nominal ainda contado (ex.: matérias/votações pendentes de sync) fica
    sem linha de coesão, e mostrar o partido dele como "—" nesse caso é
    incorreto: o partido é sabido via `filiacoes_partidarias` independente de
    voto. Escolhe, por parlamentar, a filiação vigente em `as_of` (contém essa
    data no intervalo `[data, data_desfiliacao]`) ou, na ausência de uma
    vigente, a mais recente com `data <= as_of`.
    """
    rows = session.execute(
        select(
            FiliacaoPartidaria.parlamentar_id,
            FiliacaoPartidaria.data,
            FiliacaoPartidaria.data_desfiliacao,
            Partido.sigla,
        )
        .join(Partido, Partido.id == FiliacaoPartidaria.partido_id)
        .where(
            FiliacaoPartidaria.parlamentar_id.in_(ids),
            FiliacaoPartidaria.data <= as_of,
        )
    ).all()

    melhor: dict[int, tuple[bool, datetime.date, str]] = {}
    for parlamentar_id, data, data_desfiliacao, sigla in rows:
        vigente = data_desfiliacao is None or data_desfiliacao >= as_of
        candidato = (vigente, data, sigla)
        atual = melhor.get(parlamentar_id)
        if atual is None or candidato[:2] > atual[:2]:
            melhor[parlamentar_id] = candidato
    return {parlamentar_id: sigla for parlamentar_id, (_, _, sigla) in melhor.items()}


@router.get(
    "/{camara_id}/legislaturas",
    response_model=list[LegislaturaOut],
    summary="Legislaturas da câmara (mais recente primeiro), com a atual sinalizada",
)
def listar_legislaturas(camara_id: int, session: SessionDep) -> list[LegislaturaOut]:
    """Lista as legislaturas de uma câmara.

    Retorna uma lista simples (não paginada por cursor, exceção deliberada ao
    padrão da API): o conjunto é pequeno e limitado por câmara, e `is_atual` é
    uma propriedade cross-row que precisa do conjunto inteiro para ser
    determinada — paginar quebraria esse cálculo.
    """
    if session.get(CamaraMunicipal, camara_id) is None:
        raise HTTPException(status_code=404, detail="Câmara não encontrada")

    legislaturas = _legislaturas_da_camara(session, camara_id)
    atual = legislatura_atual(legislaturas)
    atual_id = atual.id if atual else None
    return [
        LegislaturaOut(
            id=leg.id,
            numero=leg.numero,
            data_inicio=leg.data_inicio,
            data_fim=leg.data_fim,
            is_atual=leg.id == atual_id,
        )
        for leg in legislaturas
    ]


@router.get(
    "/{camara_id}/parlamentares/indicadores",
    response_model=CursorPage[ParlamentarIndicadoresOut],
    summary="Parlamentares de uma legislatura com indicadores (paginação por cursor)",
)
def listar_parlamentares_indicadores(
    camara_id: int,
    params: CursorParamsDep,
    session: SessionDep,
    legislatura_id: int | None = Query(
        None,
        description=(
            "Legislatura a consultar. Se omitido, usa a legislatura atual "
            "(is_atual=true) da câmara."
        ),
    ),
) -> CursorPage[ParlamentarIndicadoresOut]:
    """Parlamentares em exercício numa legislatura + seus indicadores dela.

    Inclui só quem teve mandato na legislatura consultada (composição daquela
    legislatura), com produtividade, presença/faltas e coesão já cruzadas para
    aquele período. Sem `legislatura_id`, usa a legislatura atual.
    """
    if session.get(CamaraMunicipal, camara_id) is None:
        raise HTTPException(status_code=404, detail="Câmara não encontrada")

    legislaturas = _legislaturas_da_camara(session, camara_id)
    if legislatura_id is not None:
        legislatura = next((leg for leg in legislaturas if leg.id == legislatura_id), None)
        if legislatura is None:
            raise HTTPException(
                status_code=404, detail="Legislatura não encontrada nesta câmara"
            )
    else:
        legislatura = legislatura_atual(legislaturas)
        if legislatura is None:
            return CursorPage(items=[], next_cursor=None, has_more=False)

    leg_id = legislatura.id

    # Página de parlamentares com mandato nesta legislatura (paginação por
    # cursor sobre o parlamentar); os indicadores são anexados em memória logo
    # abaixo, já que a junção parlamentar + produtividade + coesão + condicao
    # não cabe no `select(Model)` único que `keyset_paginate` espera.
    stmt = (
        select(Parlamentar)
        .join(
            Mandato,
            and_(
                Mandato.parlamentar_id == Parlamentar.id,
                Mandato.legislatura_id == leg_id,
            ),
        )
        .where(Parlamentar.camara_id == camara_id)
    )
    page = keyset_paginate(session, stmt, _SORT_PARLAMENTARES, params)

    ids = [p.id for p in page.items]
    if not ids:
        return CursorPage(items=[], next_cursor=page.next_cursor, has_more=page.has_more)

    prod_por_parlamentar = {
        row.parlamentar_id: row
        for row in session.scalars(
            select(IdxProdutividadeParlamentar).where(
                IdxProdutividadeParlamentar.legislatura_id == leg_id,
                IdxProdutividadeParlamentar.parlamentar_id.in_(ids),
            )
        )
    }
    coesao_por_parlamentar = {
        row.parlamentar_id: row
        for row in session.scalars(
            select(IdxCoesaoPartidaria).where(
                IdxCoesaoPartidaria.legislatura_id == leg_id,
                IdxCoesaoPartidaria.parlamentar_id.in_(ids),
            )
        )
    }
    condicao_por_parlamentar = dict(
        session.execute(
            select(Mandato.parlamentar_id, Mandato.condicao).where(
                Mandato.legislatura_id == leg_id,
                Mandato.parlamentar_id.in_(ids),
            )
        ).all()
    )
    as_of = legislatura.data_fim or datetime.datetime.now(tz=datetime.UTC).date()
    partido_por_parlamentar = _partido_por_parlamentar(session, ids, as_of)

    items = []
    for p in page.items:
        prod = prod_por_parlamentar.get(p.id)
        coesao = coesao_por_parlamentar.get(p.id)
        # Taxa de conversão = leis promulgadas / matérias propostas como autor
        # principal (0–100). None quando não há denominador (nenhuma matéria
        # proposta como autor principal) — evita 0/0 virar um "0%" enganoso.
        taxa_conversao = None
        if prod and prod.total_materias_autor_principal:
            taxa_conversao = round(
                prod.total_leis_promulgadas
                * 100
                / prod.total_materias_autor_principal,
                2,
            )
        items.append(
            ParlamentarIndicadoresOut(
                parlamentar_id=p.id,
                nome_parlamentar=p.nome_parlamentar,
                nome_completo=p.nome_completo,
                url_foto=p.url_foto,
                ativo=p.ativo,
                legislatura_id=leg_id,
                condicao=condicao_por_parlamentar.get(p.id),
                partido_sigla=partido_por_parlamentar.get(p.id),
                total_materias=prod.total_materias if prod else None,
                total_materias_autor_principal=(
                    prod.total_materias_autor_principal if prod else None
                ),
                total_materias_coautor=prod.total_materias_coautor if prod else None,
                total_leis_promulgadas=(
                    prod.total_leis_promulgadas if prod else None
                ),
                taxa_conversao=taxa_conversao,
                materias_por_tipo=prod.materias_por_tipo if prod else {},
                total_sessoes_no_periodo=prod.total_sessoes_no_periodo if prod else None,
                total_presencas=prod.total_presencas if prod else None,
                total_faltas=prod.total_faltas if prod else None,
                pct_presenca=prod.pct_presenca if prod else None,
                pct_presenca_ordem_dia=(
                    prod.pct_presenca_ordem_dia if prod else None
                ),
                pct_coesao=coesao.pct_coesao if coesao else None,
            )
        )

    return CursorPage(items=items, next_cursor=page.next_cursor, has_more=page.has_more)


@router.get(
    "/{camara_id}/materias/distribuicao",
    response_model=MateriasDistribuicaoOut,
    summary="Distribuição das matérias de uma legislatura, por tema e por mês",
)
def distribuicao_materias(
    camara_id: int,
    session: SessionDep,
    legislatura_id: int | None = Query(
        None,
        description=(
            "Legislatura a consultar. Se omitido, usa a legislatura atual "
            "(is_atual=true) da câmara."
        ),
    ),
) -> MateriasDistribuicaoOut:
    """Agrega, em SQL, as matérias apresentadas dentro do intervalo de datas da
    legislatura — uma legislatura pode ter milhares de matérias, então a
    agregação roda no banco, não como uma listagem paginada consumida pelo
    cliente (ver convenção de cruzamentos em SQL, CLAUDE.md).
    """
    if session.get(CamaraMunicipal, camara_id) is None:
        raise HTTPException(status_code=404, detail="Câmara não encontrada")

    legislaturas = _legislaturas_da_camara(session, camara_id)
    if legislatura_id is not None:
        legislatura = next((leg for leg in legislaturas if leg.id == legislatura_id), None)
        if legislatura is None:
            raise HTTPException(
                status_code=404, detail="Legislatura não encontrada nesta câmara"
            )
    else:
        legislatura = legislatura_atual(legislaturas)
        if legislatura is None:
            return MateriasDistribuicaoOut(por_tema={}, por_mes=[])

    if legislatura.data_inicio is None:
        # Sem data de início não há como escopar por intervalo — dado ausente,
        # não uma legislatura sem matérias.
        return MateriasDistribuicaoOut(por_tema={}, por_mes=[])

    params = {
        "camara_id": camara_id,
        "inicio": legislatura.data_inicio,
        "fim": legislatura.data_fim,
    }

    por_tema = dict(
        session.execute(
            text(
                """
                SELECT COALESCE(NULLIF(btrim(tema_classificado), ''), 'Não classificado') AS tema,
                       count(*)
                FROM materias_legislativas
                WHERE camara_id = :camara_id
                  AND data_apresentacao IS NOT NULL
                  AND data_apresentacao
                        BETWEEN :inicio AND COALESCE(:fim, CURRENT_DATE)
                GROUP BY tema
                ORDER BY count(*) DESC
                """
            ),
            params,
        ).all()
    )

    por_mes = [
        {"mes": mes, "total": total}
        for mes, total in session.execute(
            text(
                """
                SELECT to_char(date_trunc('month', data_apresentacao), 'YYYY-MM') AS mes,
                       count(*)
                FROM materias_legislativas
                WHERE camara_id = :camara_id
                  AND data_apresentacao IS NOT NULL
                  AND data_apresentacao
                        BETWEEN :inicio AND COALESCE(:fim, CURRENT_DATE)
                GROUP BY mes
                ORDER BY mes
                """
            ),
            params,
        ).all()
    ]

    return MateriasDistribuicaoOut(por_tema=por_tema, por_mes=por_mes)


@router.get(
    "/{camara_id}/alertas",
    response_model=list[AlertaTetoOut],
    summary="Alertas de conformidade constitucional da câmara",
)
def listar_alertas(camara_id: int, session: SessionDep) -> list[AlertaTetoConstitucional]:
    """Alertas materializados por `recalcular_indicadores` (por ora só o teto de
    vereadores). Lista simples: o conjunto é pequeno (um alerta por tipo). Um
    alerta com `excedente=false` significa "verificado e conforme"; ausência de
    qualquer alerta significa que a verificação ainda não pôde rodar (ex.:
    população do município não sincronizada do IBGE)."""
    if session.get(CamaraMunicipal, camara_id) is None:
        raise HTTPException(status_code=404, detail="Câmara não encontrada")

    return list(
        session.scalars(
            select(AlertaTetoConstitucional)
            .where(AlertaTetoConstitucional.camara_id == camara_id)
            .order_by(AlertaTetoConstitucional.tipo_alerta)
        )
    )
