"""Indicadores derivados e seus cálculos (Seção 8.4 do relatório técnico).

Três indicadores materializados, recalculados por câmara sob demanda:

- `idx_completude_camara`      — RF14: score 0–100 de completude dos dados.
- `idx_produtividade_parlamentar` — RF04: matérias propostas por tipo e % de presença.
- `idx_coesao_partidaria`      — RF05: alinhamento do parlamentar com a maioria do
                                  seu partido em cada votação nominal.

Convenção de auditabilidade (CLAUDE.md): cada linha guarda não só o valor final,
mas também os componentes/contagens que o originaram e as FKs para as entidades
de origem — nunca apenas o score.

Os cruzamentos por chave exata (parlamentar_id, votacao_id, partido_id) são feitos
em SQL declarativo, não em pandas, também conforme a convenção do projeto.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ForeignKey,
    Integer,
    Numeric,
    Table,
    Text,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from db.models import Base, CamaraMunicipal, Legislatura, Parlamentar, Partido

# Um partido precisa de ao menos este número de votos registrados numa votação
# para que exista "maioria partidária" com significado — um partido de um único
# membro seria trivialmente 100% coeso e distorceria o indicador.
MIN_MEMBROS_PARTIDO = 2


# ---------------------------------------------------------------------------
# Modelos das tabelas de indicadores
# ---------------------------------------------------------------------------


class IdxCompletudeCamara(Base):
    __tablename__ = "idx_completude_camara"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), unique=True, index=True
    )
    score: Mapped[float | None] = mapped_column(Numeric(5, 2))
    pct_materias_indexadas: Mapped[float | None] = mapped_column(Numeric(5, 2))
    pct_votacoes_nominais: Mapped[float | None] = mapped_column(Numeric(5, 2))
    pct_sessoes_com_presenca: Mapped[float | None] = mapped_column(Numeric(5, 2))
    # componentes brutos, para auditoria do score
    total_materias: Mapped[int] = mapped_column(Integer, default=0)
    materias_indexadas: Mapped[int] = mapped_column(Integer, default=0)
    total_votacoes: Mapped[int] = mapped_column(Integer, default=0)
    votacoes_com_voto_nominal: Mapped[int] = mapped_column(Integer, default=0)
    total_sessoes: Mapped[int] = mapped_column(Integer, default=0)
    sessoes_com_presenca: Mapped[int] = mapped_column(Integer, default=0)
    calculado_em: Mapped[datetime.datetime | None] = mapped_column(
        server_default=func.now()
    )

    camara: Mapped[CamaraMunicipal] = relationship()


class IdxProdutividadeParlamentar(Base):
    __tablename__ = "idx_produtividade_parlamentar"
    __table_args__ = (
        # Granularidade por legislatura: uma linha por parlamentar POR
        # legislatura (não mais um valor vitalício). Um recém-eleito não deve
        # ser comparado a sessões/matérias de legislaturas em que nem estava
        # em exercício — ver docstring de `calcular_produtividade`.
        UniqueConstraint(
            "parlamentar_id",
            "legislatura_id",
            name="uq_idx_produtividade_parlamentar_legislatura",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    legislatura_id: Mapped[int] = mapped_column(
        ForeignKey("legislaturas.id"), index=True
    )
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), index=True
    )
    total_materias: Mapped[int] = mapped_column(Integer, default=0)
    # Autoria principal (tipo_participacao='autor') vs coautoria ('coautor'),
    # contadas separadamente — a soma é `total_materias`.
    total_materias_autor_principal: Mapped[int] = mapped_column(Integer, default=0)
    total_materias_coautor: Mapped[int] = mapped_column(Integer, default=0)
    # {tipo_de_materia: quantidade} — matérias propostas por tipo (auditável)
    materias_por_tipo: Mapped[dict[str, int]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    # `total_sessoes_no_periodo`/`total_presencas` são os nomes canônicos;
    # `sessoes_rastreadas`/`sessoes_presente` são mantidos com os mesmos valores
    # por compatibilidade com consumidores anteriores da API.
    sessoes_rastreadas: Mapped[int] = mapped_column(Integer, default=0)
    sessoes_presente: Mapped[int] = mapped_column(Integer, default=0)
    total_sessoes_no_periodo: Mapped[int] = mapped_column(Integer, default=0)
    total_presencas: Mapped[int] = mapped_column(Integer, default=0)
    total_faltas: Mapped[int] = mapped_column(Integer, default=0)
    pct_presenca: Mapped[float | None] = mapped_column(Numeric(5, 2))
    calculado_em: Mapped[datetime.datetime | None] = mapped_column(
        server_default=func.now()
    )

    parlamentar: Mapped[Parlamentar] = relationship()
    legislatura: Mapped[Legislatura] = relationship()


class IdxCoesaoPartidaria(Base):
    __tablename__ = "idx_coesao_partidaria"
    __table_args__ = (
        # Granularidade por legislatura, como em `idx_produtividade_parlamentar`.
        UniqueConstraint(
            "parlamentar_id",
            "legislatura_id",
            name="uq_idx_coesao_parlamentar_legislatura",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    legislatura_id: Mapped[int] = mapped_column(
        ForeignKey("legislaturas.id"), index=True
    )
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), index=True
    )
    # Partido de referência quando o parlamentar teve um único partido no conjunto
    # de votos considerados; nulo se votou por mais de um partido no período.
    partido_id: Mapped[int | None] = mapped_column(
        ForeignKey("partidos.id"), index=True
    )
    total_votos_considerados: Mapped[int] = mapped_column(Integer, default=0)
    votos_alinhados: Mapped[int] = mapped_column(Integer, default=0)
    pct_coesao: Mapped[float | None] = mapped_column(Numeric(5, 2))
    observacao: Mapped[str | None] = mapped_column(Text)
    calculado_em: Mapped[datetime.datetime | None] = mapped_column(
        server_default=func.now()
    )

    parlamentar: Mapped[Parlamentar] = relationship()
    legislatura: Mapped[Legislatura] = relationship()
    partido: Mapped[Partido | None] = relationship()


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def _pct(part: int, whole: int) -> Decimal | None:
    """Percentual 0–100 arredondado a 2 casas, ou None se o denominador é 0."""
    if not whole:
        return None
    return (Decimal(part) * 100 / Decimal(whole)).quantize(Decimal("0.01"))


def _upsert(
    session: Session, table: Table, rows: list[dict[str, Any]], conflict_cols: list[str]
) -> int:
    """`INSERT ... ON CONFLICT DO UPDATE` idempotente por `conflict_cols`.

    `calculado_em` é sempre reescrito com `now()` no update, para refletir o
    momento do último recálculo.
    """
    if not rows:
        return 0
    update_cols = [c.name for c in table.columns if c.name not in ("id", *conflict_cols)]
    stmt = pg_insert(table).values(rows)
    set_ = {c: stmt.excluded[c] for c in update_cols}
    if "calculado_em" in table.c:
        set_["calculado_em"] = func.now()
    stmt = stmt.on_conflict_do_update(index_elements=conflict_cols, set_=set_)
    session.execute(stmt)
    session.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# (1) Completude por câmara
# ---------------------------------------------------------------------------


def calcular_completude(session: Session, camara_id: int) -> IdxCompletudeCamara | None:
    """Score 0–100 de completude dos dados de uma câmara.

    Média de três componentes, cada um em 0–100:
    - % de matérias com `indexacao` preenchida;
    - % de votações que registram votos nominais;
    - % de sessões que registram presença.

    Componentes sem denominador (ex.: câmara sem votações) são omitidos da média,
    em vez de contarem como zero — para não punir ausência de dado como se fosse
    dado ruim. Se nenhum componente tem denominador, o score é 0.
    """
    total_materias, materias_indexadas = session.execute(
        text(
            """
            SELECT count(*),
                   count(*) FILTER (
                       WHERE indexacao IS NOT NULL AND btrim(indexacao) <> ''
                   )
            FROM materias_legislativas
            WHERE camara_id = :camara_id
            """
        ),
        {"camara_id": camara_id},
    ).one()

    total_votacoes, votacoes_com_voto_nominal = session.execute(
        text(
            """
            SELECT count(*),
                   count(*) FILTER (WHERE vn.votacao_id IS NOT NULL)
            FROM votacoes v
            JOIN sessoes_plenarias s ON s.id = v.sessao_id
            LEFT JOIN (SELECT DISTINCT votacao_id FROM votos_nominais) vn
                   ON vn.votacao_id = v.id
            WHERE s.camara_id = :camara_id
            """
        ),
        {"camara_id": camara_id},
    ).one()

    total_sessoes, sessoes_com_presenca = session.execute(
        text(
            """
            SELECT count(*),
                   count(*) FILTER (WHERE pr.sessao_id IS NOT NULL)
            FROM sessoes_plenarias s
            LEFT JOIN (SELECT DISTINCT sessao_id FROM presencas) pr
                   ON pr.sessao_id = s.id
            WHERE s.camara_id = :camara_id
            """
        ),
        {"camara_id": camara_id},
    ).one()

    pct_indexadas = _pct(materias_indexadas, total_materias)
    pct_nominais = _pct(votacoes_com_voto_nominal, total_votacoes)
    pct_presenca = _pct(sessoes_com_presenca, total_sessoes)

    componentes = [c for c in (pct_indexadas, pct_nominais, pct_presenca) if c is not None]
    score = (
        (sum(componentes) / len(componentes)).quantize(Decimal("0.01"))
        if componentes
        else Decimal("0.00")
    )

    _upsert(
        session,
        IdxCompletudeCamara.__table__,
        [
            {
                "camara_id": camara_id,
                "score": score,
                "pct_materias_indexadas": pct_indexadas,
                "pct_votacoes_nominais": pct_nominais,
                "pct_sessoes_com_presenca": pct_presenca,
                "total_materias": total_materias,
                "materias_indexadas": materias_indexadas,
                "total_votacoes": total_votacoes,
                "votacoes_com_voto_nominal": votacoes_com_voto_nominal,
                "total_sessoes": total_sessoes,
                "sessoes_com_presenca": sessoes_com_presenca,
            }
        ],
        ["camara_id"],
    )
    return session.scalar(
        select(IdxCompletudeCamara).where(IdxCompletudeCamara.camara_id == camara_id)
    )


# ---------------------------------------------------------------------------
# (2) Produtividade por parlamentar
# ---------------------------------------------------------------------------


def calcular_produtividade(
    session: Session, camara_id: int, legislatura: Legislatura
) -> int:
    """Produtividade e presença de cada parlamentar **em uma legislatura**.

    Materializa uma linha por parlamentar que teve mandato na `legislatura`
    dada (não um valor vitalício): matérias propostas, presenças e faltas
    contadas apenas dentro daquela legislatura. Assim, um recém-eleito não é
    comparado a sessões/matérias de legislaturas em que nem estava em exercício
    — o que antes o fazia aparecer com produtividade/presença artificialmente
    baixas (câmaras como Cascavel têm sessões desde 2013).

    Componentes, todos restritos à `legislatura`:
    - `total_materias_autor_principal` / `total_materias_coautor`: autorias
      (`tipo_participacao` 'autor' e 'coautor') de matérias cuja
      `data_apresentacao` cai no intervalo da legislatura; `total_materias` é a
      soma das duas.
    - `total_presencas` / `total_faltas`: presenças confirmadas e ausências,
      sobre `total_sessoes_no_periodo` = sessões daquela legislatura dentro do
      período de exercício do parlamentar E com algum registro de presença (de
      qualquer parlamentar — exclui sessões cuja presença nunca foi digitada,
      para não virarem "falta" fantasma). Presenças + faltas = total.

    O período de exercício usa `mandatos.data_inicio_mandato`/`data_fim_mandato`
    quando o SAPL os informa (mais preciso — cobre suplentes que só assumiram
    parte da legislatura), caindo para o intervalo da própria legislatura caso
    contrário.

    `sessoes_rastreadas`/`sessoes_presente` recebem os mesmos valores de
    `total_sessoes_no_periodo`/`total_presencas` (compat). Retorna quantas
    linhas foram materializadas.

    NOTA: parlamentares cadastrados em duplicidade no SAPL (mesma pessoa, dois
    `Parlamentar.id` — ver `scripts/check_duplicate_parlamentares.py`) seguem
    tendo presença/autoria divididas entre os dois ids; é problema de identidade
    da origem, não de cálculo, e o merge (manual) fica fora deste indicador.
    """
    leg_id = legislatura.id
    params = {"camara_id": camara_id, "leg_id": leg_id}

    # presenças/faltas por parlamentar, dentro desta legislatura e do período
    # de exercício de cada um. Só entram parlamentares com mandato nesta
    # legislatura (JOIN mandatos por leg_id).
    presencas: dict[int, int] = {}
    rastreadas_por_parlamentar: dict[int, int] = {}
    for parlamentar_id, rastreadas, presente in session.execute(
        text(
            """
            WITH mandato_periodos AS (
                SELECT m.parlamentar_id,
                       COALESCE(m.data_inicio_mandato, l.data_inicio) AS inicio,
                       COALESCE(m.data_fim_mandato, l.data_fim, CURRENT_DATE) AS fim
                FROM mandatos m
                JOIN legislaturas l ON l.id = m.legislatura_id
                JOIN parlamentares p
                       ON p.id = m.parlamentar_id AND p.camara_id = :camara_id
                WHERE m.legislatura_id = :leg_id
                  AND COALESCE(m.data_inicio_mandato, l.data_inicio) IS NOT NULL
            ),
            sessoes_rastreaveis AS (
                SELECT DISTINCT s.id, s.data
                FROM sessoes_plenarias s
                JOIN presencas pr ON pr.sessao_id = s.id
                WHERE s.camara_id = :camara_id
                  AND s.legislatura_id = :leg_id
                  AND s.data IS NOT NULL
            ),
            sessoes_do_mandato AS (
                SELECT DISTINCT mp.parlamentar_id, sr.id AS sessao_id
                FROM mandato_periodos mp
                JOIN sessoes_rastreaveis sr ON sr.data BETWEEN mp.inicio AND mp.fim
            )
            SELECT mp.parlamentar_id,
                   count(sdm.sessao_id) AS sessoes_rastreadas,
                   count(*) FILTER (WHERE pr.presente) AS sessoes_presente
            FROM mandato_periodos mp
            LEFT JOIN sessoes_do_mandato sdm ON sdm.parlamentar_id = mp.parlamentar_id
            LEFT JOIN presencas pr
                   ON pr.sessao_id = sdm.sessao_id
                  AND pr.parlamentar_id = mp.parlamentar_id
            GROUP BY mp.parlamentar_id
            """
        ),
        params,
    ):
        rastreadas_por_parlamentar[parlamentar_id] = rastreadas
        presencas[parlamentar_id] = presente

    # autorias (autor principal x coautor) e matérias por tipo, de matérias
    # apresentadas dentro do intervalo da legislatura.
    autor_principal: dict[int, int] = defaultdict(int)
    coautor: dict[int, int] = defaultdict(int)
    tipos: dict[int, dict[str, int]] = defaultdict(dict)
    for parlamentar_id, participacao, tipo_materia, cnt in session.execute(
        text(
            """
            SELECT a.parlamentar_id,
                   a.tipo_participacao,
                   COALESCE(m.tipo, 'Não classificado') AS tipo_materia,
                   count(*)
            FROM autorias a
            JOIN parlamentares p ON p.id = a.parlamentar_id AND p.camara_id = :camara_id
            JOIN materias_legislativas m ON m.id = a.materia_id
            JOIN legislaturas l ON l.id = :leg_id
            WHERE m.data_apresentacao IS NOT NULL
              AND l.data_inicio IS NOT NULL
              AND m.data_apresentacao
                    BETWEEN l.data_inicio AND COALESCE(l.data_fim, CURRENT_DATE)
            GROUP BY a.parlamentar_id, a.tipo_participacao, m.tipo
            """
        ),
        params,
    ):
        if participacao == "autor":
            autor_principal[parlamentar_id] += cnt
        elif participacao == "coautor":
            coautor[parlamentar_id] += cnt
        tipos[parlamentar_id][tipo_materia] = (
            tipos[parlamentar_id].get(tipo_materia, 0) + cnt
        )

    rows = []
    for parlamentar_id, rastreadas in rastreadas_por_parlamentar.items():
        presente = presencas.get(parlamentar_id, 0)
        faltas = rastreadas - presente
        n_autor = autor_principal.get(parlamentar_id, 0)
        n_coautor = coautor.get(parlamentar_id, 0)
        rows.append(
            {
                "parlamentar_id": parlamentar_id,
                "legislatura_id": leg_id,
                "camara_id": camara_id,
                "total_materias": n_autor + n_coautor,
                "total_materias_autor_principal": n_autor,
                "total_materias_coautor": n_coautor,
                "materias_por_tipo": tipos.get(parlamentar_id, {}),
                "sessoes_rastreadas": rastreadas,
                "sessoes_presente": presente,
                "total_sessoes_no_periodo": rastreadas,
                "total_presencas": presente,
                "total_faltas": faltas,
                "pct_presenca": _pct(presente, rastreadas),
            }
        )
    return _upsert(
        session,
        IdxProdutividadeParlamentar.__table__,
        rows,
        ["parlamentar_id", "legislatura_id"],
    )


# ---------------------------------------------------------------------------
# (3) Coesão partidária
# ---------------------------------------------------------------------------


def calcular_coesao(session: Session, camara_id: int, legislatura_id: int) -> int:
    """% de votos alinhados com a maioria do partido, **numa legislatura**.

    Materializa uma linha por parlamentar que votou em votações da `legislatura`
    dada (via `sessoes_plenarias.legislatura_id`, preenchido pelo backfill). A
    granularidade por legislatura evita misturar comportamento de mandatos
    distintos do mesmo parlamentar num único número vitalício.

    O partido é resolvido **por data**, voto a voto: para cada voto nominal,
    busca-se em `filiacoes_partidarias` o registro cujo intervalo
    `[data, data_desfiliacao]` contém a data da votação (`votacoes.data_hora`),
    com `data_desfiliacao` nula contando como intervalo em aberto. Isso é
    essencial porque parlamentares trocam de partido no meio do mandato — usar
    um "partido atual" fixo atribuiria votos antigos ao partido errado. Sem
    filiação cobrindo a data (janela entre desfiliação e nova filiação, ou
    votação sem `data_hora`), o voto é **dado ausente** e não entra no cálculo.

    Havendo overlap de filiações (dado inconsistente na origem), escolhe-se de
    forma determinística a filiação com `data` mais recente que ainda cobre a
    data do voto (`DISTINCT ON ... ORDER BY f.data DESC`).

    Para cada (votação, partido) determina-se o voto majoritário — descartando
    empates e partidos com menos de `MIN_MEMBROS_PARTIDO` votos naquela votação.
    A coesão do parlamentar é `votos_alinhados / votos_considerados`. Retorna
    quantas linhas foram materializadas.
    """
    linhas = session.execute(
        text(
            """
            WITH voto_ctx AS (
                -- Um partido por (parlamentar, votação), resolvido pela filiação
                -- vigente na data da votação. DISTINCT ON + ORDER BY f.data DESC
                -- desempata eventual overlap ficando com a filiação mais recente
                -- que ainda cobre a data. Sem filiação cobrindo a data (inclusive
                -- data_hora nula) → sem linha → voto ausente do cálculo.
                -- Restrito à legislatura pela sessão da votação (:leg_id).
                SELECT DISTINCT ON (vn.parlamentar_id, vn.votacao_id)
                       vn.parlamentar_id, vn.votacao_id, vn.voto, f.partido_id
                FROM votos_nominais vn
                JOIN votacoes v ON v.id = vn.votacao_id
                JOIN sessoes_plenarias s
                       ON s.id = v.sessao_id
                      AND s.camara_id = :camara_id
                      AND s.legislatura_id = :leg_id
                JOIN filiacoes_partidarias f
                       ON f.parlamentar_id = vn.parlamentar_id
                      AND f.partido_id IS NOT NULL
                      AND f.data IS NOT NULL
                      AND v.data_hora::date >= f.data
                      AND (
                          f.data_desfiliacao IS NULL
                          OR v.data_hora::date <= f.data_desfiliacao
                      )
                WHERE vn.voto IS NOT NULL
                ORDER BY vn.parlamentar_id, vn.votacao_id, f.data DESC
            ),
            contagem AS (
                SELECT votacao_id, partido_id, voto, count(*) AS cnt
                FROM voto_ctx
                GROUP BY votacao_id, partido_id, voto
            ),
            ranqueado AS (
                SELECT votacao_id, partido_id, voto, cnt,
                       rank() OVER (
                           PARTITION BY votacao_id, partido_id ORDER BY cnt DESC
                       ) AS rnk,
                       sum(cnt) OVER (
                           PARTITION BY votacao_id, partido_id
                       ) AS total_membros
                FROM contagem
            ),
            topo AS (
                SELECT votacao_id, partido_id, voto, total_membros
                FROM ranqueado
                WHERE rnk = 1
            ),
            maioria AS (
                -- HAVING count(*) = 1 descarta empates no 1º lugar
                SELECT votacao_id, partido_id,
                       min(voto) AS voto_majoritario,
                       min(total_membros) AS total_membros
                FROM topo
                GROUP BY votacao_id, partido_id
                HAVING count(*) = 1 AND min(total_membros) >= :min_membros
            )
            SELECT vc.parlamentar_id,
                   count(*) AS considerados,
                   count(*) FILTER (WHERE vc.voto = maj.voto_majoritario) AS alinhados,
                   CASE WHEN count(DISTINCT vc.partido_id) = 1
                        THEN min(vc.partido_id) END AS partido_id
            FROM voto_ctx vc
            JOIN maioria maj
                   ON maj.votacao_id = vc.votacao_id
                  AND maj.partido_id = vc.partido_id
            GROUP BY vc.parlamentar_id
            """
        ),
        {
            "camara_id": camara_id,
            "leg_id": legislatura_id,
            "min_membros": MIN_MEMBROS_PARTIDO,
        },
    ).all()

    rows = []
    for parlamentar_id, considerados, alinhados, partido_id in linhas:
        rows.append(
            {
                "parlamentar_id": parlamentar_id,
                "legislatura_id": legislatura_id,
                "camara_id": camara_id,
                "partido_id": partido_id,
                "total_votos_considerados": considerados,
                "votos_alinhados": alinhados,
                "pct_coesao": _pct(alinhados, considerados),
                "observacao": (
                    None
                    if partido_id is not None
                    else "múltiplos partidos no período considerado"
                ),
            }
        )
    return _upsert(
        session,
        IdxCoesaoPartidaria.__table__,
        rows,
        ["parlamentar_id", "legislatura_id"],
    )


def recalcular_indicadores(session: Session, camara_id: int) -> dict[str, int]:
    """Recalcula os indicadores de uma câmara.

    Completude é câmara-inteira (uma linha). Produtividade e coesão são
    recalculadas **por legislatura**: itera cada legislatura da câmara e
    materializa uma linha por parlamentar em exercício naquela legislatura.
    Retorna contagens por tipo (produtividade/coesão somam sobre todas as
    legislaturas).
    """
    calcular_completude(session, camara_id)

    legislaturas = session.scalars(
        select(Legislatura).where(Legislatura.camara_id == camara_id)
    ).all()

    n_prod = 0
    n_coesao = 0
    for legislatura in legislaturas:
        n_prod += calcular_produtividade(session, camara_id, legislatura)
        n_coesao += calcular_coesao(session, camara_id, legislatura.id)

    return {
        "completude": 1,
        "legislaturas": len(legislaturas),
        "produtividade": n_prod,
        "coesao": n_coesao,
    }
