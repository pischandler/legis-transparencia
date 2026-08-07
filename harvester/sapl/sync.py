"""Sincronização idempotente dos dados do SAPL para o schema núcleo (db/models.py).

Upsert por `sapl_id_origem`, sempre escopado pela câmara (`camara_id`) já
cadastrada em `camaras_municipais` — este módulo não cria municípios/câmaras,
apenas popula os dados legislativos de uma câmara existente. Reexecuções nunca
duplicam registros (RNF01): cada tabela tem uma `UniqueConstraint` sobre
`(<pai>, sapl_id_origem)` (ou uma chave natural equivalente) e o upsert usa
`INSERT ... ON CONFLICT DO UPDATE` sobre essa constraint.

A função de entrada recebe a URL base da instância como parâmetro, para reuso
direto em outras câmaras SAPL nas Fases 2 e 3:

    from db.session import SessionLocal
    from harvester.sapl.sync import sync_camara

    with SessionLocal() as session:
        stats = await sync_camara(session, "https://sapl.cascavel.pr.leg.br", camara_id=1)
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, TypeVar

from sqlalchemy import Table, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from db.indicators import recalcular_indicadores
from db.models import (
    Autoria,
    Comissao,
    FiliacaoPartidaria,
    Legislatura,
    Mandato,
    MateriaLegislativa,
    NormaJuridica,
    Parlamentar,
    Partido,
    Presenca,
    PresencaOrdemDia,
    SessaoPlenaria,
    Tramitacao,
    Votacao,
    VotoNominal,
)
from harvester.sapl.client import TIPO_AUTOR_PARLAMENTAR, SaplClient

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1000

# Número de etapas reportadas ao usuário durante `sync_camara`, uma por campo
# de `SyncStats`, nesta ordem: parlamentares, legislaturas, partidos,
# filiações, mandatos, matérias, autorias, comissões, tramitações, normas
# jurídicas, sessões, backfill de legislatura nas sessões, presenças, presenças
# de ordem do dia, votações, votos nominais, recálculo de indicadores. A ordem
# respeita as dependências de FK (ver docstring de `sync_camara`) — comissões
# não depende de nada além da câmara, mas roda depois de matérias/autorias por
# convenção de agrupamento temático (matéria legislativa); tramitações e normas
# jurídicas dependem de matérias já sincronizadas; presenças e presenças de
# ordem do dia dependem de sessões. Votações e votos nominais são buscados
# dentro de uma única função (`_sync_votacoes_e_votos`, por dependerem dos
# mesmos lookups auxiliares), mas reportados como duas etapas distintas por
# serem conjuntos grandes o bastante (9.591 votações, 43.868 votos nominais em
# Cascavel) para merecer indicação própria de progresso. A última etapa
# (recálculo de indicadores) só faz sentido depois de TODOS os dados
# sincronizados, por isso fecha a lista.
TOTAL_SYNC_STEPS = 17

T = TypeVar("T")


def _chunked(items: list[T], size: int) -> Iterator[list[T]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _dedupe_by_key(
    rows: list[dict[str, Any]], key_cols: list[str]
) -> list[dict[str, Any]]:
    """Remove duplicatas pela chave de conflito, mantendo a última ocorrência.

    Necessário porque `INSERT ... ON CONFLICT` não permite que um único comando
    afete a mesma linha duas vezes — e a API do SAPL pode conter registros com
    ids distintos mas mesma chave natural (ex.: presenças duplicadas para o
    mesmo parlamentar na mesma sessão).
    """
    deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        key = tuple(row[c] for c in key_cols)
        deduped[key] = row
    return list(deduped.values())


def _upsert(
    session: Session,
    table: Table,
    rows: list[dict[str, Any]],
    conflict_cols: list[str],
) -> int:
    """`INSERT ... ON CONFLICT DO UPDATE` em lotes, sem precisar dos ids gerados.

    Retorna o número de linhas efetivamente upsertadas (após deduplicação).
    """
    if not rows:
        return 0
    rows = _dedupe_by_key(rows, conflict_cols)
    update_cols = [c.name for c in table.columns if c.name not in ("id", *conflict_cols)]
    for chunk in _chunked(rows, CHUNK_SIZE):
        stmt = pg_insert(table).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=conflict_cols,
            set_={col: stmt.excluded[col] for col in update_cols},
        )
        session.execute(stmt)
    session.commit()
    return len(rows)


def _upsert_with_ids(
    session: Session,
    table: Table,
    rows: list[dict[str, Any]],
    conflict_cols: list[str],
    *,
    return_key: str = "sapl_id_origem",
    preserve_cols: tuple[str, ...] = (),
) -> dict[Any, int]:
    """Como `_upsert`, mas retorna `{<return_key>: id}` via `RETURNING`.

    Usado para tabelas que outras sincronizações precisam referenciar por FK
    (parlamentares, matérias, sessões, votações, legislaturas). `return_key` é a
    coluna cujo valor mapeia para o `id` gerado — por padrão `sapl_id_origem`,
    mas partidos usam `sigla` (chave natural nacional, sem `sapl_id_origem`).

    `preserve_cols` fica de fora do `SET` do `ON CONFLICT`: são colunas locais,
    que não vêm da fonte e não podem ser sobrescritas por ela. Sem isso, uma
    coluna ausente em `rows` seria zerada a cada coleta (o `excluded` dela é
    NULL), apagando dado que o SAPL nem conhece.
    """
    id_by_key: dict[Any, int] = {}
    if not rows:
        return id_by_key
    rows = _dedupe_by_key(rows, conflict_cols)
    update_cols = [
        c.name
        for c in table.columns
        if c.name not in ("id", *conflict_cols, *preserve_cols)
    ]
    for chunk in _chunked(rows, CHUNK_SIZE):
        stmt = pg_insert(table).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=conflict_cols,
            set_={col: stmt.excluded[col] for col in update_cols},
        ).returning(table.c.id, table.c[return_key])
        for row_id, key in session.execute(stmt):
            id_by_key[key] = row_id
    session.commit()
    return id_by_key


@dataclass
class SyncStats:
    parlamentares: int = 0
    legislaturas: int = 0
    partidos: int = 0
    filiacoes: int = 0
    mandatos: int = 0
    materias: int = 0
    autorias: int = 0
    comissoes: int = 0
    tramitacoes: int = 0
    normas: int = 0
    sessoes: int = 0
    sessoes_legislatura_backfill: int = 0
    presencas: int = 0
    presencas_ordem_dia: int = 0
    votacoes: int = 0
    votos_nominais: int = 0


async def _sync_parlamentares(
    session: Session, client: SaplClient, camara_id: int
) -> dict[int, int]:
    parlamentares = await client.get_parlamentares()
    rows = [
        {
            "camara_id": camara_id,
            "sapl_id_origem": p.id,
            "nome_completo": p.nome_completo,
            "nome_parlamentar": p.nome_parlamentar,
            "sexo": p.sexo,
            "email": p.email,
            "ativo": p.ativo,
            "url_foto": p.fotografia,
        }
        for p in parlamentares
    ]
    id_by_sapl = _upsert_with_ids(
        session,
        Parlamentar.__table__,
        rows,
        ["camara_id", "sapl_id_origem"],
        # A mescla de duplicados é decisão humana gravada localmente; o SAPL não
        # a conhece e não pode desfazê-la a cada coleta.
        preserve_cols=("mesclado_em_parlamentar_id",),
    )
    # `ativo` NÃO entra em `preserve_cols`: é dado legítimo da fonte e precisa
    # ser atualizado a cada coleta. O que a fonte não pode fazer é desfazer a
    # promoção da mescla — daí o mapa abaixo, com o `ativo` recém-vindo do SAPL
    # por parlamentar, que `_redirecionar_mesclados` usa para recompor o valor
    # do canônico (ver a docstring de lá).
    ativo_por_parlamentar = {
        id_by_sapl[row["sapl_id_origem"]]: bool(row["ativo"])
        for row in rows
        if row["sapl_id_origem"] in id_by_sapl
    }
    return _redirecionar_mesclados(session, id_by_sapl, ativo_por_parlamentar)


def _redirecionar_mesclados(
    session: Session,
    id_by_sapl: dict[int, int],
    ativo_por_parlamentar: dict[int, bool] | None = None,
) -> dict[int, int]:
    """Aponta os cadastros já mesclados para o seu id canônico.

    Sem isto, a mescla duraria só até a próxima sincronização: o SAPL continua
    devolvendo o cadastro duplicado (ele não sabe que unificamos nada), o upsert
    o reencontra por `sapl_id_origem`, e mandatos/votos/presenças novos seriam
    gravados de novo no id absorvido — refazendo a divisão do histórico que a
    mescla acabou de corrigir, sem nenhum sinal de erro.

    Reafirma `ativo = false` nos absorvidos e **repõe a promoção de `ativo` no
    canônico**, porque essa coluna *é* sobrescrita pela fonte a cada coleta.

    A promoção precisa ser refeita aqui porque a mescla e a fonte discordam por
    construção. `db/duplicados.py` faz o canônico herdar `ativo=true` de
    qualquer membro do grupo, já que o canônico é escolhido por volume de
    atuação em plenário — o que tende a favorecer o cadastro ANTIGO, que o SAPL
    reporta como inativo, enquanto o mandato em curso está no cadastro recente,
    que foi absorvido. Sem repor, cada `sync-sapl` reverte a mescla e o
    parlamentar em exercício some de `GET /parlamentares?ativo=true`.

    Aconteceu de fato em Cascavel: Alécio Espínola e Aldonir Cabral voltaram a
    `ativo=false` após uma coleta, apesar de mandato até 2028. A regra de
    negócio `test_canonico_em_exercicio_esta_ativo` foi quem pegou.

    `ativo_por_parlamentar` traz o `ativo` recém-lido da fonte, por
    `parlamentar_id` — precisa vir de fora porque, no banco, o valor dos
    absorvidos acaba de ser forçado para `false` e não serve mais como
    evidência de que a pessoa está em exercício.
    """
    if not id_by_sapl:
        return id_by_sapl

    mesclados = {
        pid: canonico
        for pid, canonico in session.execute(
            select(
                Parlamentar.id, Parlamentar.mesclado_em_parlamentar_id
            ).where(
                Parlamentar.id.in_(list(id_by_sapl.values())),
                Parlamentar.mesclado_em_parlamentar_id.is_not(None),
            )
        ).all()
    }
    if not mesclados:
        return id_by_sapl

    session.execute(
        update(Parlamentar.__table__)
        .where(Parlamentar.__table__.c.id.in_(list(mesclados)))
        .values(ativo=False)
    )

    # Canônicos que devem voltar a ativo: aqueles em que a fonte reporta algum
    # membro do grupo (o próprio canônico ou um absorvido) como ativo. Só
    # promove, nunca rebaixa — mesma regra de `db/duplicados.py`: "algum
    # cadastro da pessoa está ativo" é evidência de que ela está ativa, e um
    # cadastro obsoleto inativo não prova o contrário.
    ativo_por_parlamentar = ativo_por_parlamentar or {}
    canonicos_a_promover = {
        canonico
        for absorvido, canonico in mesclados.items()
        if ativo_por_parlamentar.get(absorvido) or ativo_por_parlamentar.get(canonico)
    }
    if canonicos_a_promover:
        session.execute(
            update(Parlamentar.__table__)
            .where(Parlamentar.__table__.c.id.in_(sorted(canonicos_a_promover)))
            .values(ativo=True)
        )
        logger.info(
            "%d canônico(s) tiveram ativo=true reposto após a coleta "
            "(a fonte reporta o cadastro absorvido como ativo): %s",
            len(canonicos_a_promover),
            sorted(canonicos_a_promover),
        )

    session.commit()
    logger.info(
        "%d cadastro(s) mesclado(s) redirecionado(s) para o id canônico: %s",
        len(mesclados),
        mesclados,
    )
    return {sapl: mesclados.get(pid, pid) for sapl, pid in id_by_sapl.items()}


async def _sync_legislaturas(
    session: Session, client: SaplClient, camara_id: int
) -> dict[int, int]:
    legislaturas = await client.get_legislaturas()
    rows = [
        {
            "camara_id": camara_id,
            "sapl_id_origem": leg.id,
            "numero": leg.numero,
            "data_inicio": leg.data_inicio,
            "data_fim": leg.data_fim,
        }
        for leg in legislaturas
    ]
    return _upsert_with_ids(
        session, Legislatura.__table__, rows, ["camara_id", "sapl_id_origem"]
    )


async def _sync_partidos(session: Session, client: SaplClient) -> dict[int, int]:
    """Sincroniza partidos e retorna `{sapl_partido_id: partido_id local}`.

    Partidos são nacionais (compartilhados entre câmaras), então a chave natural
    é `sigla` — não são escopados por câmara nem carregam `sapl_id_origem` (o
    mesmo partido tem ids distintos em instâncias SAPL diferentes). O upsert é
    keyed em `sigla`; o mapa de saída faz a ponte do id do partido nesta
    instância SAPL para o `id` local, para `mandatos`/`filiacoes` resolverem a FK.
    """
    partidos = await client.get_partidos()
    rows = [{"sigla": p.sigla, "nome_completo": p.nome} for p in partidos]
    id_by_sigla = _upsert_with_ids(
        session, Partido.__table__, rows, ["sigla"], return_key="sigla"
    )
    return {p.id: id_by_sigla[p.sigla] for p in partidos if p.sigla in id_by_sigla}


async def _sync_filiacoes(
    session: Session,
    client: SaplClient,
    parlamentares_map: dict[int, int],
    partidos_map: dict[int, int],
) -> int:
    filiacoes = await client.get_filiacoes()
    rows = []
    skipped = 0
    for f in filiacoes:
        parlamentar_id = parlamentares_map.get(f.parlamentar)
        if parlamentar_id is None:
            skipped += 1
            continue
        rows.append(
            {
                "parlamentar_id": parlamentar_id,
                # Partido não resolvido vira NULL (a filiação em si ainda é um
                # dado válido); só a ausência do parlamentar inviabiliza a linha.
                "partido_id": partidos_map.get(f.partido),
                "sapl_id_origem": f.id,
                "data": f.data,
                "data_desfiliacao": f.data_desfiliacao,
            }
        )
    if skipped:
        logger.warning(
            "%d filiações ignoradas: parlamentar não sincronizado", skipped
        )
    return _upsert(
        session,
        FiliacaoPartidaria.__table__,
        rows,
        ["parlamentar_id", "sapl_id_origem"],
    )


async def _sync_mandatos(
    session: Session,
    client: SaplClient,
    parlamentares_map: dict[int, int],
    legislaturas_map: dict[int, int],
) -> int:
    mandatos = await client.get_mandatos()
    rows = []
    skipped = 0
    for m in mandatos:
        parlamentar_id = parlamentares_map.get(m.parlamentar)
        legislatura_id = legislaturas_map.get(m.legislatura)
        if parlamentar_id is None or legislatura_id is None:
            skipped += 1
            continue
        rows.append(
            {
                "parlamentar_id": parlamentar_id,
                "legislatura_id": legislatura_id,
                # O endpoint de mandato do SAPL não traz partido — a filiação
                # partidária vem de `filiacoes_partidarias`, não daqui.
                "partido_id": None,
                "sapl_id_origem": m.id,
                "votos_recebidos": m.votos_recebidos,
                "condicao": "titular" if m.titular else "suplente",
                "situacao": None,
                # Período efetivo do mandato — mais preciso que o da
                # legislatura para escopar cálculos de presença (ver
                # `db/models.py::Mandato` e `db/indicators.py::calcular_produtividade`).
                "data_inicio_mandato": m.data_inicio_mandato,
                "data_fim_mandato": m.data_fim_mandato,
            }
        )
    if skipped:
        logger.warning(
            "%d mandatos ignorados: parlamentar ou legislatura não sincronizado",
            skipped,
        )
    return _upsert(
        session, Mandato.__table__, rows, ["parlamentar_id", "legislatura_id"]
    )


def _backfill_legislatura_em_sessoes(session: Session, camara_id: int) -> int:
    """Preenche `sessoes_plenarias.legislatura_id` por intervalo de datas.

    O endpoint de sessões do SAPL não referencia a legislatura diretamente
    (por isso `_sync_sessoes` grava `legislatura_id = None`). Aqui resolvemos o
    vínculo depois de legislaturas e sessões estarem sincronizadas: para cada
    sessão sem legislatura, achamos a legislatura da mesma câmara cujo intervalo
    [data_inicio, data_fim] contém a data da sessão. Cruzamento declarativo em
    SQL (join por intervalo), não em pandas, conforme CLAUDE.md. Retorna o
    número de sessões efetivamente preenchidas.
    """
    stmt = text(
        """
        UPDATE sessoes_plenarias AS s
        SET legislatura_id = l.id
        FROM legislaturas AS l
        WHERE s.legislatura_id IS NULL
          AND s.camara_id = :camara_id
          AND l.camara_id = s.camara_id
          AND s.data IS NOT NULL
          AND l.data_inicio IS NOT NULL
          AND l.data_fim IS NOT NULL
          AND s.data BETWEEN l.data_inicio AND l.data_fim
        """
    )
    result = session.execute(stmt, {"camara_id": camara_id})
    session.commit()
    return result.rowcount


async def _sync_materias(
    session: Session, client: SaplClient, camara_id: int
) -> dict[int, int]:
    tipos = await client.get_tipos_materia()
    materias = await client.get_materias_legislativas()
    rows = [
        {
            "camara_id": camara_id,
            "sapl_id_origem": m.id,
            "tipo": tipos.get(m.tipo) if m.tipo is not None else None,
            "numero": m.numero,
            "ano": m.ano,
            "ementa": m.ementa,
            "indexacao": m.indexacao,
            "data_apresentacao": m.data_apresentacao,
            "url_texto_original": m.texto_original,
        }
        for m in materias
    ]
    return _upsert_with_ids(
        session, MateriaLegislativa.__table__, rows, ["camara_id", "sapl_id_origem"]
    )


async def _sync_autorias(
    session: Session,
    client: SaplClient,
    materias_map: dict[int, int],
    parlamentares_map: dict[int, int],
) -> int:
    """Sincroniza `materia/autoria`, resolvendo o parlamentar via `base/autor`.

    `SaplAutoria.autor` não é o id do parlamentar — é o id de `base/autor`,
    tabela polimórfica de "quem pode autorar uma matéria" (parlamentar,
    comissão, bancada, poder executivo etc.). Resolver direto por
    `parlamentares_map.get(a.autor)` (como uma versão anterior deste código
    fazia) produz atribuição SILENCIOSAMENTE ERRADA sempre que o id de
    `base/autor` colide com o `sapl_id_origem` de outro parlamentar — não
    apenas matérias perdidas, matérias creditadas à pessoa errada. Por isso o
    lookup de dois passos abaixo é obrigatório: `autor` -> `base/autor.id` ->
    (se `tipo == TIPO_AUTOR_PARLAMENTAR`) `object_id` -> `sapl_id_origem` do
    parlamentar -> `parlamentar_id` local.
    """
    autores = await client.get_autores()
    parlamentar_sapl_id_por_autor_id = {
        au.id: au.object_id
        for au in autores
        if au.tipo == TIPO_AUTOR_PARLAMENTAR and au.object_id is not None
    }

    autorias = await client.get_autorias()
    rows = []
    nao_parlamentar = 0
    nao_sincronizado = 0
    for a in autorias:
        parlamentar_sapl_id = parlamentar_sapl_id_por_autor_id.get(a.autor)
        if parlamentar_sapl_id is None:
            # Autor não é um parlamentar individual (comissão, bancada, poder
            # executivo etc.) — legítimo e esperado, fora do escopo de
            # `autorias` (que só modela autoria por parlamentar). Não é lacuna
            # de sincronização.
            nao_parlamentar += 1
            continue

        materia_id = materias_map.get(a.materia)
        parlamentar_id = parlamentares_map.get(parlamentar_sapl_id)
        if materia_id is None or parlamentar_id is None:
            nao_sincronizado += 1
            continue

        rows.append(
            {
                "materia_id": materia_id,
                "parlamentar_id": parlamentar_id,
                "sapl_id_origem": a.id,
                "tipo_participacao": "autor" if a.primeiro_autor else "coautor",
            }
        )
    if nao_parlamentar:
        logger.info(
            "%d autorias fora de escopo: autor não é um parlamentar individual "
            "(comissão, bancada, poder executivo etc.)",
            nao_parlamentar,
        )
    if nao_sincronizado:
        logger.warning(
            "%d autorias ignoradas: matéria ou parlamentar não sincronizado",
            nao_sincronizado,
        )
    return _upsert(session, Autoria.__table__, rows, ["materia_id", "sapl_id_origem"])


async def _sync_comissoes(
    session: Session, client: SaplClient, camara_id: int
) -> dict[int, int]:
    tipos = await client.get_tipos_comissao()
    comissoes = await client.get_comissoes()
    rows = [
        {
            "camara_id": camara_id,
            "sapl_id_origem": c.id,
            "nome": c.nome,
            "tipo": tipos.get(c.tipo) if c.tipo is not None else None,
            "ativa": c.ativa,
        }
        for c in comissoes
    ]
    return _upsert_with_ids(
        session, Comissao.__table__, rows, ["camara_id", "sapl_id_origem"]
    )


async def _sync_tramitacoes(
    session: Session,
    client: SaplClient,
    materias_map: dict[int, int],
) -> int:
    status = await client.get_status_tramitacao()
    unidades = await client.get_unidades_tramitacao()
    tramitacoes = await client.get_tramitacoes()
    rows = []
    skipped = 0
    for t in tramitacoes:
        materia_id = materias_map.get(t.materia)
        if materia_id is None:
            skipped += 1
            continue
        rows.append(
            {
                "materia_id": materia_id,
                "sapl_id_origem": t.id,
                "data": t.data_tramitacao,
                "unidade_local": (
                    unidades.get(t.unidade_tramitacao_local)
                    if t.unidade_tramitacao_local is not None
                    else None
                ),
                "status_descricao": (
                    status.get(t.status) if t.status is not None else None
                ),
            }
        )
    if skipped:
        logger.warning(
            "%d tramitações ignoradas: matéria não sincronizada", skipped
        )
    return _upsert(
        session, Tramitacao.__table__, rows, ["materia_id", "sapl_id_origem"]
    )


async def _sync_normas(
    session: Session,
    client: SaplClient,
    camara_id: int,
    materias_map: dict[int, int],
) -> int:
    tipos = await client.get_tipos_norma()
    normas = await client.get_normas_juridicas()
    rows = [
        {
            "camara_id": camara_id,
            # matéria de origem resolvida quando existe e já foi sincronizada;
            # nula caso contrário (norma sem projeto de origem, ou matéria fora
            # do conjunto) — a norma em si continua sendo um dado válido, e o FK
            # nulo apenas a exclui dos cruzamentos que dependem da autoria.
            "materia_id": (
                materias_map.get(n.materia) if n.materia is not None else None
            ),
            "sapl_id_origem": n.id,
            "tipo": tipos.get(n.tipo) if n.tipo is not None else None,
            "numero": n.numero,
            "ano": n.ano,
            "data": n.data,
            "ementa": n.ementa,
            "url_texto_integral": n.texto_integral,
        }
        for n in normas
    ]
    return _upsert(
        session, NormaJuridica.__table__, rows, ["camara_id", "sapl_id_origem"]
    )


async def _sync_sessoes(
    session: Session, client: SaplClient, camara_id: int
) -> dict[int, int]:
    tipos = await client.get_tipos_sessao()
    sessoes = await client.get_sessoes_plenarias()
    rows = [
        {
            "camara_id": camara_id,
            "sapl_id_origem": s.id,
            # legislaturas não são sincronizadas por este harvester (fora do
            # escopo pedido); a FK fica nula até um harvester dedicado existir.
            "legislatura_id": None,
            "data": s.data_inicio,
            "tipo_sessao": tipos.get(s.tipo) if s.tipo is not None else None,
        }
        for s in sessoes
    ]
    return _upsert_with_ids(
        session, SessaoPlenaria.__table__, rows, ["camara_id", "sapl_id_origem"]
    )


async def _sync_presencas(
    session: Session,
    client: SaplClient,
    sessoes_map: dict[int, int],
    parlamentares_map: dict[int, int],
) -> int:
    presencas = await client.get_presencas()
    rows = []
    skipped = 0
    for p in presencas:
        sessao_id = sessoes_map.get(p.sessao_plenaria)
        parlamentar_id = parlamentares_map.get(p.parlamentar)
        if sessao_id is None or parlamentar_id is None:
            skipped += 1
            continue
        rows.append(
            {
                "sessao_id": sessao_id,
                "parlamentar_id": parlamentar_id,
                # O endpoint sessao/sessaoplenariapresenca só lista comparecimentos
                # efetivos (não há registro para ausência), então cada linha
                # sincronizada implica presença confirmada.
                "presente": True,
                "justificativa": None,
            }
        )
    if skipped:
        logger.warning(
            "%d presenças ignoradas: sessão ou parlamentar não sincronizado", skipped
        )
    return _upsert(session, Presenca.__table__, rows, ["sessao_id", "parlamentar_id"])


async def _sync_presencas_ordem_dia(
    session: Session,
    client: SaplClient,
    sessoes_map: dict[int, int],
    parlamentares_map: dict[int, int],
) -> int:
    presencas = await client.get_presencas_ordem_dia()
    rows = []
    skipped = 0
    for p in presencas:
        sessao_id = sessoes_map.get(p.sessao_plenaria)
        parlamentar_id = parlamentares_map.get(p.parlamentar)
        if sessao_id is None or parlamentar_id is None:
            skipped += 1
            continue
        rows.append(
            {
                "sessao_id": sessao_id,
                "parlamentar_id": parlamentar_id,
                # sessao/presencaordemdia, como sessaoplenariapresenca, só lista
                # comparecimentos — cada linha implica presença confirmada.
                "presente": True,
            }
        )
    if skipped:
        logger.warning(
            "%d presenças de ordem do dia ignoradas: sessão ou parlamentar não "
            "sincronizado",
            skipped,
        )
    return _upsert(
        session, PresencaOrdemDia.__table__, rows, ["sessao_id", "parlamentar_id"]
    )


async def _sync_votacoes_e_votos(
    session: Session,
    client: SaplClient,
    materias_map: dict[int, int],
    sessoes_map: dict[int, int],
    parlamentares_map: dict[int, int],
) -> tuple[dict[int, int], int]:
    logger.info("[15/%d] Sincronizando votações...", TOTAL_SYNC_STEPS)
    resultados = await client.get_tipos_resultado_votacao()
    registros = await client.get_registros_votacao()
    votos = await client.get_votos_parlamentares()

    # RegistroVotacao não referencia a sessão plenária diretamente na API do
    # SAPL — só OrdemDia e ExpedienteMateria (os dois pontos de pauta a que uma
    # votação pode pertencer) carregam `sessao_plenaria`. Resolvemos por eles.
    ordens = await client.get_ordens_dia()
    expedientes = await client.get_expedientes_materia()
    sessao_por_ordem = {o.id: o.sessao_plenaria for o in ordens if o.sessao_plenaria is not None}
    sessao_por_expediente = {
        e.id: e.sessao_plenaria for e in expedientes if e.sessao_plenaria is not None
    }

    votacoes_nominais_ids = {v.votacao for v in votos}

    votacao_rows = []
    skipped = 0
    for r in registros:
        sapl_sessao_id: int | None = None
        if r.ordem is not None:
            sapl_sessao_id = sessao_por_ordem.get(r.ordem)
        elif r.expediente is not None:
            sapl_sessao_id = sessao_por_expediente.get(r.expediente)

        sessao_id = sessoes_map.get(sapl_sessao_id) if sapl_sessao_id is not None else None
        if sessao_id is None:
            # A UniqueConstraint de votacoes é (sessao_id, sapl_id_origem); sem
            # sessao_id resolvido não há como fazer upsert idempotente da linha
            # (NULL nunca colide em UNIQUE), então a ignoramos e registramos.
            skipped += 1
            continue

        materia_id = materias_map.get(r.materia) if r.materia is not None else None
        votacao_rows.append(
            {
                "materia_id": materia_id,
                "sessao_id": sessao_id,
                "sapl_id_origem": r.id,
                "data_hora": r.data_hora,
                "tipo": "nominal" if r.id in votacoes_nominais_ids else "simbólica",
                "resultado": (
                    resultados.get(r.tipo_resultado_votacao)
                    if r.tipo_resultado_votacao is not None
                    else None
                ),
                "votos_sim": r.numero_votos_sim,
                "votos_nao": r.numero_votos_nao,
                "abstencoes": r.numero_abstencoes,
            }
        )
    if skipped:
        logger.warning(
            "%d votações ignoradas: sessão plenária não resolvida via ordem/expediente",
            skipped,
        )

    votacoes_map = _upsert_with_ids(
        session, Votacao.__table__, votacao_rows, ["sessao_id", "sapl_id_origem"]
    )

    logger.info("[16/%d] Sincronizando votos nominais...", TOTAL_SYNC_STEPS)
    voto_rows = []
    skipped_votos = 0
    for v in votos:
        votacao_id = votacoes_map.get(v.votacao)
        parlamentar_id = parlamentares_map.get(v.parlamentar)
        if votacao_id is None or parlamentar_id is None:
            skipped_votos += 1
            continue
        voto_rows.append(
            {
                "votacao_id": votacao_id,
                "parlamentar_id": parlamentar_id,
                "voto": v.voto,
            }
        )
    if skipped_votos:
        logger.warning(
            "%d votos nominais ignorados: votação ou parlamentar não sincronizado",
            skipped_votos,
        )
    n_votos = _upsert(session, VotoNominal.__table__, voto_rows, ["votacao_id", "parlamentar_id"])

    return votacoes_map, n_votos


async def sync_camara(session: Session, base_url: str, camara_id: int) -> SyncStats:
    """Sincroniza os dados legislativos de uma câmara SAPL já cadastrada.

    `base_url` é a URL da instância (ex.: `https://sapl.cascavel.pr.leg.br`);
    `camara_id` é o id em `camaras_municipais` ao qual os dados serão vinculados.
    A ordem respeita as dependências de chave estrangeira do schema núcleo:
    parlamentares primeiro; depois legislaturas e partidos (independentes);
    filiações (parlamentar+partido) e mandatos (parlamentar+legislatura);
    matérias e autorias (matéria+parlamentar); comissões (sem dependência,
    só a câmara), tramitações e normas jurídicas (dependem de matérias já
    sincronizadas); sessões; o backfill de `legislatura_id` nas sessões (por
    intervalo de datas, uma vez que legislaturas e sessões já existem); e por
    fim presenças, presenças de ordem do dia e votações/votos nominais — que
    dependem dos conjuntos anteriores já estarem sincronizados.

    Ao final de uma sincronização bem-sucedida, recalcula automaticamente os
    indicadores derivados da câmara (`db.indicators.recalcular_indicadores`) —
    completude, produtividade e coesão partidária ficam sempre em dia com os
    dados recém-coletados, sem exigir um passo manual separado.
    """
    async with SaplClient(base_url) as client:
        logger.info("Sincronizando câmara %s a partir de %s", camara_id, base_url)

        logger.info("[1/%d] Sincronizando parlamentares...", TOTAL_SYNC_STEPS)
        parlamentares_map = await _sync_parlamentares(session, client, camara_id)

        logger.info("[2/%d] Sincronizando legislaturas...", TOTAL_SYNC_STEPS)
        legislaturas_map = await _sync_legislaturas(session, client, camara_id)

        logger.info("[3/%d] Sincronizando partidos...", TOTAL_SYNC_STEPS)
        partidos_map = await _sync_partidos(session, client)

        logger.info("[4/%d] Sincronizando filiações partidárias...", TOTAL_SYNC_STEPS)
        n_filiacoes = await _sync_filiacoes(
            session, client, parlamentares_map, partidos_map
        )

        logger.info("[5/%d] Sincronizando mandatos...", TOTAL_SYNC_STEPS)
        n_mandatos = await _sync_mandatos(
            session, client, parlamentares_map, legislaturas_map
        )

        logger.info("[6/%d] Sincronizando matérias legislativas...", TOTAL_SYNC_STEPS)
        materias_map = await _sync_materias(session, client, camara_id)

        logger.info("[7/%d] Sincronizando autorias...", TOTAL_SYNC_STEPS)
        n_autorias = await _sync_autorias(
            session, client, materias_map, parlamentares_map
        )

        logger.info("[8/%d] Sincronizando comissões...", TOTAL_SYNC_STEPS)
        comissoes_map = await _sync_comissoes(session, client, camara_id)

        logger.info("[9/%d] Sincronizando tramitações...", TOTAL_SYNC_STEPS)
        n_tramitacoes = await _sync_tramitacoes(session, client, materias_map)

        logger.info("[10/%d] Sincronizando normas jurídicas...", TOTAL_SYNC_STEPS)
        n_normas = await _sync_normas(session, client, camara_id, materias_map)

        logger.info("[11/%d] Sincronizando sessões plenárias...", TOTAL_SYNC_STEPS)
        sessoes_map = await _sync_sessoes(session, client, camara_id)

        logger.info(
            "[12/%d] Preenchendo legislatura das sessões (por intervalo de datas)...",
            TOTAL_SYNC_STEPS,
        )
        n_backfill = _backfill_legislatura_em_sessoes(session, camara_id)
        logger.info("%d sessões vinculadas a uma legislatura.", n_backfill)

        logger.info("[13/%d] Sincronizando presenças...", TOTAL_SYNC_STEPS)
        n_presencas = await _sync_presencas(
            session, client, sessoes_map, parlamentares_map
        )

        logger.info(
            "[14/%d] Sincronizando presenças de ordem do dia...", TOTAL_SYNC_STEPS
        )
        n_presencas_od = await _sync_presencas_ordem_dia(
            session, client, sessoes_map, parlamentares_map
        )

        # Etapas 15 e 16 (votações e votos nominais) são logadas dentro de
        # `_sync_votacoes_e_votos`, já que ambas dependem dos mesmos lookups
        # auxiliares buscados nessa função (ordens do dia, expedientes etc.).
        votacoes_map, n_votos = await _sync_votacoes_e_votos(
            session, client, materias_map, sessoes_map, parlamentares_map
        )

    stats = SyncStats(
        parlamentares=len(parlamentares_map),
        legislaturas=len(legislaturas_map),
        partidos=len(partidos_map),
        filiacoes=n_filiacoes,
        mandatos=n_mandatos,
        materias=len(materias_map),
        autorias=n_autorias,
        comissoes=len(comissoes_map),
        tramitacoes=n_tramitacoes,
        normas=n_normas,
        sessoes=len(sessoes_map),
        sessoes_legislatura_backfill=n_backfill,
        presencas=n_presencas,
        presencas_ordem_dia=n_presencas_od,
        votacoes=len(votacoes_map),
        votos_nominais=n_votos,
    )
    logger.info("Sincronização concluída: %s", stats)

    # Última etapa: recalcula os indicadores derivados (completude,
    # produtividade, coesão partidária) com os dados recém-sincronizados, para
    # que fiquem sempre em dia sem passo manual (`db/indicators.py`).
    logger.info("[16/%d] Recalculando indicadores derivados...", TOTAL_SYNC_STEPS)
    indicadores = recalcular_indicadores(session, camara_id)
    logger.info("Indicadores recalculados: %s", indicadores)

    return stats
