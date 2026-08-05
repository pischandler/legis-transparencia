"""Deduplicação de parlamentares cadastrados mais de uma vez na mesma instância SAPL.

O SAPL não impede que a mesma pessoa seja cadastrada duas vezes (em Cascavel,
"Aldonir Cabral" existe nos ids 1 e 44). Cada cadastro fica com um pedaço do
histórico — um concentra os mandatos e votos, o outro fica quase vazio — e todo
indicador por parlamentar sai subestimado para ambos, sem nenhum sinal de erro.

Este módulo faz duas coisas, deliberadamente separadas:

1. `detectar_duplicados` — agrupa por `(camara_id, nome_completo)` e mede a
   atividade de cada id (mandatos com votação apurada, votos nominais,
   presenças). Só **sugere** o canônico: o mais ativo. Nome igual é indício,
   não prova — homônimos reais existem, e a sugestão é uma heurística de
   volume, não uma identificação de pessoa.
2. `planejar_merge` / `aplicar_merge` — repontam as FKs dos duplicados para o
   canônico. Só rodam sobre ids que um humano informou explicitamente.

Por que a separação é rígida: a mescla **destrói dados**. Quando duplicado e
canônico têm registros que colidem na mesma chave natural (dois mandatos na
mesma legislatura, duas presenças na mesma sessão), a linha do duplicado é
apagada — não há como repontá-la sem violar a UNIQUE. Isso não é reversível
por `mesclado_em_parlamentar_id`, então `planejar_merge` existe justamente para
que esse número seja visto antes (o CLI é dry-run por padrão).

Fluxo:

    python -m scripts.duplicados_parlamentares listar --camara-id 1
    python -m scripts.duplicados_parlamentares confirmar 1 44            # dry-run
    python -m scripts.duplicados_parlamentares confirmar 1 44 --aplicar
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import Select, Table, delete, func, inspect, select, update
from sqlalchemy.orm import Session

# `Base.metadata` só conhece as tabelas dos módulos efetivamente importados, e
# a mescla varre o metadata para achar o que repontar. Sem estes imports, as
# tabelas de indicadores seriam classificadas como "ausentes do schema" e seus
# registros ficariam apontando para o cadastro absorvido — falha silenciosa,
# porque o relatório diria "ausente" em vez de acusar erro. Mesmo motivo pelo
# qual `alembic/env.py` importa `db.indicators`.
import db.indicators  # registra as tabelas idx_* em Base.metadata
from db.models import Autoria, Base, Mandato, Parlamentar, Presenca, VotoNominal

logger = logging.getLogger(__name__)

# As tabelas de enriquecimento (TSE etc.) dependem de a fonte já ter sido
# integrada; onde não foi, o módulo não existe. Ausência real é tratada em
# `_resolver_tabela`.
try:  # pragma: no cover - depende de quais fontes já foram integradas
    import db.enriquecimento  # noqa: F401
except ImportError:  # pragma: no cover
    logger.debug("db.enriquecimento indisponível; tabelas do TSE fora do merge.")


@dataclass(frozen=True)
class TabelaComParlamentar:
    """Uma tabela cuja FK `parlamentar_id` precisa acompanhar a mescla.

    `chave_natural` são as **outras** colunas que formam uma UNIQUE junto com
    `parlamentar_id`. É o que distingue "posso repontar tudo" de "vou colidir":
    se canônico e duplicado têm linhas com a mesma chave natural, apenas uma
    pode sobreviver (ver `_ids_perdedores`). Tabela sem chave natural aqui é
    sempre repontada por inteiro, sem perda.

    `derivada` marca tabela de indicador — conteúdo calculado a partir das
    tabelas núcleo, não coletado. Aí repontar seria errado duas vezes: o valor
    do duplicado foi calculado sobre registros que acabaram de mudar de dono
    (ficaria desatualizado) e colidiria com a linha equivalente do canônico. As
    linhas do duplicado são **apagadas** e o próximo `recalcular_indicadores`
    as reconstrói a partir do estado já unificado. Não apagar seria pior que
    repontar: a linha órfã continuaria sendo servida pela API, atribuindo
    produtividade a um cadastro que não tem mais registro nenhum.
    """

    tabela: str
    chave_natural: tuple[str, ...] = ()
    derivada: bool = False


# Toda tabela do schema com FK para `parlamentares` precisa estar nesta lista:
# uma que fique de fora continua apontando para um cadastro marcado como
# duplicata, e o dado some silenciosamente dos indicadores (que passam a
# consultar o canônico). Ao criar uma tabela nova com `parlamentar_id`,
# acrescente-a aqui — `test_duplicados_parlamentares.py` verifica que a lista
# cobre todas as FKs declaradas no metadata.
TABELAS_COM_PARLAMENTAR: tuple[TabelaComParlamentar, ...] = (
    TabelaComParlamentar("mandatos", chave_natural=("legislatura_id",)),
    TabelaComParlamentar("filiacoes_partidarias", chave_natural=("sapl_id_origem",)),
    TabelaComParlamentar("autorias"),
    TabelaComParlamentar("pareceres"),
    TabelaComParlamentar("presencas", chave_natural=("sessao_id",)),
    TabelaComParlamentar("presencas_ordem_dia", chave_natural=("sessao_id",)),
    TabelaComParlamentar("votos_nominais", chave_natural=("votacao_id",)),
    TabelaComParlamentar(
        "vinculos_parlamentar_tse_pendentes", chave_natural=("candidato_sq_candidato",)
    ),
    TabelaComParlamentar("doacoes_campanha_tse"),
    # `socio_id` é a chave natural porque a UNIQUE é `(socio_id,
    # parlamentar_id)` — mesma forma do vínculo TSE. Consequência desejada: se
    # canônico e duplicado tinham sugestão para o MESMO sócio (o caso típico,
    # já que cadastros duplicados têm o mesmo nome e portanto o mesmo score), a
    # linha do duplicado é descartada e a do canônico prevalece. Isso também
    # protege o índice UNIQUE parcial "um confirmado por sócio": sobra sempre
    # no máximo uma linha por `socio_id`.
    TabelaComParlamentar("vinculos_parlamentar_socio", chave_natural=("socio_id",)),
    TabelaComParlamentar("idx_produtividade_parlamentar", derivada=True),
    TabelaComParlamentar("idx_coesao_partidaria", derivada=True),
)


# ---------------------------------------------------------------------------
# Detecção
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AtividadeParlamentar:
    """Volume de registros de um cadastro — insumo para escolher o canônico."""

    parlamentar_id: int
    sapl_id_origem: int | None
    nome_completo: str
    nome_parlamentar: str | None
    ativo: bool | None
    mesclado_em_parlamentar_id: int | None
    # Mandatos com `votos_recebidos` preenchido: o SAPL só apura votação para
    # quem de fato disputou e assumiu a cadeira por eleição, então é o sinal
    # mais forte de "este é o cadastro real" — mais do que a simples existência
    # de um mandato, que pode ter sido criado vazio.
    mandatos_com_votos: int
    votos_nominais: int
    presencas: int
    # Exibida ao revisor mas deliberadamente FORA de `atividade_total`: nos
    # dados reais de Cascavel ela frequentemente aponta para o outro id do par
    # (um cadastro concentra os votos e presenças, o outro as autorias). Somá-la
    # tornaria a sugestão instável; escondê-la faria o revisor decidir sem ver o
    # sinal que contradiz a sugestão. Fica visível, sem votar.
    autorias: int

    @property
    def atividade_total(self) -> int:
        """Soma bruta de mandatos apurados + votos + presenças, para ordenar.

        Não tem significado próprio (mistura unidades diferentes) — serve para
        destacar qual cadastro concentra a atuação em plenário. Note que ela
        **não** inclui autorias: ver o comentário do campo acima.
        """
        return self.mandatos_com_votos + self.votos_nominais + self.presencas

    @property
    def mesclado(self) -> bool:
        return self.mesclado_em_parlamentar_id is not None


@dataclass(frozen=True)
class GrupoDuplicado:
    """Cadastros de uma câmara que compartilham o mesmo `nome_completo`."""

    camara_id: int
    nome_completo: str
    membros: tuple[AtividadeParlamentar, ...]

    @property
    def sugestao_canonico(self) -> AtividadeParlamentar:
        """O membro não-mesclado mais ativo. Sugestão, não veredito."""
        candidatos = [m for m in self.membros if not m.mesclado] or list(self.membros)
        return max(candidatos, key=lambda m: (m.atividade_total, -m.parlamentar_id))

    @property
    def resolvido(self) -> bool:
        """True quando só resta um cadastro não-mesclado no grupo."""
        return sum(1 for m in self.membros if not m.mesclado) <= 1


def _contagem_por_parlamentar(
    session: Session, coluna, ids: list[int], *, filtro=None
) -> dict[int, int]:
    stmt = select(coluna, func.count()).where(coluna.in_(ids)).group_by(coluna)
    if filtro is not None:
        stmt = stmt.where(filtro)
    return {pid: total for pid, total in session.execute(stmt)}


def detectar_duplicados(session: Session, camara_id: int) -> list[GrupoDuplicado]:
    """Grupos de cadastros com o mesmo `nome_completo` na câmara.

    Somente leitura. Compara `nome_completo` sem normalização de acento/caixa de
    propósito: é a mesma instância SAPL, então uma duplicata real tende a ter a
    string idêntica, e afrouxar a comparação aqui traria homônimos e variações
    de grafia para uma fila cujo desfecho é destrutivo.
    """
    linhas = session.execute(
        select(
            Parlamentar.id,
            Parlamentar.sapl_id_origem,
            Parlamentar.nome_completo,
            Parlamentar.nome_parlamentar,
            Parlamentar.ativo,
            Parlamentar.mesclado_em_parlamentar_id,
        )
        .where(Parlamentar.camara_id == camara_id)
        .order_by(Parlamentar.nome_completo, Parlamentar.id)
    ).all()

    por_nome: dict[str, list] = {}
    for linha in linhas:
        por_nome.setdefault(linha.nome_completo, []).append(linha)
    duplicados = {n: ls for n, ls in por_nome.items() if len(ls) > 1}
    if not duplicados:
        return []

    ids = [linha.id for ls in duplicados.values() for linha in ls]
    mandatos = _contagem_por_parlamentar(
        session,
        Mandato.parlamentar_id,
        ids,
        filtro=Mandato.votos_recebidos.is_not(None),
    )
    votos = _contagem_por_parlamentar(session, VotoNominal.parlamentar_id, ids)
    presencas = _contagem_por_parlamentar(session, Presenca.parlamentar_id, ids)
    autorias = _contagem_por_parlamentar(session, Autoria.parlamentar_id, ids)

    grupos = []
    for nome in sorted(duplicados):
        membros = tuple(
            AtividadeParlamentar(
                parlamentar_id=linha.id,
                sapl_id_origem=linha.sapl_id_origem,
                nome_completo=linha.nome_completo,
                nome_parlamentar=linha.nome_parlamentar,
                ativo=linha.ativo,
                mesclado_em_parlamentar_id=linha.mesclado_em_parlamentar_id,
                mandatos_com_votos=mandatos.get(linha.id, 0),
                votos_nominais=votos.get(linha.id, 0),
                presencas=presencas.get(linha.id, 0),
                autorias=autorias.get(linha.id, 0),
            )
            for linha in duplicados[nome]
        )
        grupos.append(
            GrupoDuplicado(camara_id=camara_id, nome_completo=nome, membros=membros)
        )
    return grupos


# ---------------------------------------------------------------------------
# Plano de mescla
# ---------------------------------------------------------------------------


@dataclass
class MudancaTabela:
    """Efeito previsto (ou aplicado) da mescla sobre uma tabela."""

    tabela: str
    ausente: bool = False
    redirecionados: int = 0
    # Linhas do duplicado que colidem com uma linha do canônico na mesma chave
    # natural e por isso são APAGADAS, não repontadas. Perda de dado real —
    # daí ser reportada em separado, e não somada aos redirecionados.
    descartados: int = 0
    # Linhas de tabela derivada (indicador) apagadas para serem recalculadas.
    # Contadas à parte de `descartados` de propósito: não são perda, e misturar
    # as duas faria o aviso de irreversibilidade disparar sem motivo.
    removidos_recalculaveis: int = 0
    antes_canonico: int = 0
    derivada: bool = False

    @property
    def depois_canonico(self) -> int:
        return self.antes_canonico + self.redirecionados


@dataclass
class PlanoMerge:
    canonico_id: int
    canonico_nome: str
    duplicado_ids: list[int]
    mudancas: list[MudancaTabela] = field(default_factory=list)
    aplicado: bool = False

    @property
    def total_redirecionados(self) -> int:
        return sum(m.redirecionados for m in self.mudancas)

    @property
    def total_descartados(self) -> int:
        return sum(m.descartados for m in self.mudancas)

    @property
    def total_recalculaveis(self) -> int:
        return sum(m.removidos_recalculaveis for m in self.mudancas)


def _resolver_tabela(session: Session, nome: str) -> Table | None:
    """A `Table` do metadata, ou None se ela não existe neste schema/banco.

    Nem toda fonte já foi integrada em toda implantação (as tabelas do TSE, por
    exemplo, entram com o harvester correspondente). Uma tabela ausente é
    ignorada e reportada como tal, em vez de quebrar a mescla — mas ausente por
    engano seria perda silenciosa, por isso o plano a exibe explicitamente.
    """
    tabela = Base.metadata.tables.get(nome)
    if tabela is None:
        return None
    if not inspect(session.get_bind()).has_table(nome):
        return None
    return tabela


def _ids_perdedores(
    tabela: Table, chave_natural: tuple[str, ...], canonico_id: int, duplicado_ids: list[int]
) -> Select:
    """Subconsulta com os ids que precisam ser apagados antes de repontar.

    Para cada valor de chave natural entre canônico e duplicados, sobrevive uma
    linha só: a do canônico se existir (preserva o histórico do cadastro que
    fica), senão a de menor id (determinístico). O resto colidiria com a UNIQUE
    no momento do UPDATE.
    """
    todos = [canonico_id, *duplicado_ids]
    ordem = [
        (tabela.c.parlamentar_id == canonico_id).desc(),
        tabela.c.id.asc(),
    ]
    ranqueado = (
        select(
            tabela.c.id,
            func.row_number()
            .over(partition_by=[tabela.c[c] for c in chave_natural], order_by=ordem)
            .label("rn"),
        )
        .where(tabela.c.parlamentar_id.in_(todos))
        .subquery()
    )
    return select(ranqueado.c.id).where(ranqueado.c.rn > 1)


def _validar_ids(
    session: Session, canonico_id: int, duplicado_ids: list[int]
) -> tuple[Parlamentar, list[int]]:
    canonico = session.get(Parlamentar, canonico_id)
    if canonico is None:
        raise ValueError(f"Parlamentar canônico id={canonico_id} não encontrado.")
    if canonico.mesclado_em_parlamentar_id is not None:
        raise ValueError(
            f"Parlamentar id={canonico_id} já foi mesclado em "
            f"id={canonico.mesclado_em_parlamentar_id} — use esse id como canônico."
        )

    # Ordem preservada e sem repetição: o CLI recebe os ids como o humano
    # digitou, e repetir um id duplicaria contagens no relatório.
    unicos = list(dict.fromkeys(duplicado_ids))
    if not unicos:
        raise ValueError("Informe ao menos um id duplicado.")
    if canonico_id in unicos:
        raise ValueError(
            f"id={canonico_id} aparece como canônico e como duplicado ao mesmo tempo."
        )

    for dup_id in unicos:
        duplicado = session.get(Parlamentar, dup_id)
        if duplicado is None:
            raise ValueError(f"Parlamentar duplicado id={dup_id} não encontrado.")
        if duplicado.camara_id != canonico.camara_id:
            raise ValueError(
                f"id={dup_id} é da câmara {duplicado.camara_id} e id={canonico_id} da "
                f"câmara {canonico.camara_id} — mesclar entre câmaras não faz sentido."
            )
        alvo = duplicado.mesclado_em_parlamentar_id
        if alvo is not None and alvo != canonico_id:
            raise ValueError(
                f"id={dup_id} já foi mesclado em id={alvo}; mesclar de novo em "
                f"id={canonico_id} criaria uma cadeia sem rastro da primeira decisão."
            )
    return canonico, unicos


def planejar_merge(
    session: Session, canonico_id: int, duplicado_ids: list[int]
) -> PlanoMerge:
    """Calcula o efeito da mescla **sem alterar nada** (dry-run)."""
    canonico, duplicados = _validar_ids(session, canonico_id, duplicado_ids)
    plano = PlanoMerge(
        canonico_id=canonico_id,
        canonico_nome=canonico.nome_completo,
        duplicado_ids=duplicados,
    )

    for spec in TABELAS_COM_PARLAMENTAR:
        tabela = _resolver_tabela(session, spec.tabela)
        if tabela is None:
            plano.mudancas.append(MudancaTabela(tabela=spec.tabela, ausente=True))
            continue

        coluna = tabela.c.parlamentar_id
        alvo = session.scalar(
            select(func.count()).select_from(tabela).where(coluna.in_(duplicados))
        )
        antes = session.scalar(
            select(func.count()).select_from(tabela).where(coluna == canonico_id)
        )

        if spec.derivada:
            plano.mudancas.append(
                MudancaTabela(
                    tabela=spec.tabela,
                    removidos_recalculaveis=alvo,
                    antes_canonico=antes,
                    derivada=True,
                )
            )
            continue

        descartados = 0
        if spec.chave_natural:
            descartados = session.scalar(
                select(func.count()).select_from(
                    _ids_perdedores(
                        tabela, spec.chave_natural, canonico_id, duplicados
                    ).subquery()
                )
            )
        plano.mudancas.append(
            MudancaTabela(
                tabela=spec.tabela,
                redirecionados=alvo - descartados,
                descartados=descartados,
                antes_canonico=antes,
            )
        )
    return plano


def aplicar_merge(
    session: Session, canonico_id: int, duplicado_ids: list[int]
) -> PlanoMerge:
    """Executa a mescla — tudo numa transação só.

    Atomicidade não é detalhe: se as FKs fossem repontadas em transações
    separadas, uma falha no meio deixaria metade do histórico no canônico e
    metade no duplicado, um estado pior que o original e sem sinal externo.
    """
    plano = planejar_merge(session, canonico_id, duplicado_ids)
    duplicados = plano.duplicado_ids

    try:
        for spec, mudanca in zip(TABELAS_COM_PARLAMENTAR, plano.mudancas, strict=True):
            if mudanca.ausente:
                continue
            tabela = Base.metadata.tables[spec.tabela]
            if spec.derivada:
                session.execute(
                    delete(tabela).where(tabela.c.parlamentar_id.in_(duplicados))
                )
                continue
            if spec.chave_natural:
                perdedores = _ids_perdedores(
                    tabela, spec.chave_natural, canonico_id, duplicados
                )
                session.execute(
                    delete(tabela).where(
                        tabela.c.id.in_(perdedores.scalar_subquery())
                    )
                )
            session.execute(
                update(tabela)
                .where(tabela.c.parlamentar_id.in_(duplicados))
                .values(parlamentar_id=canonico_id)
            )

        # O canônico herda `ativo=True` se QUALQUER membro do grupo estava ativo.
        #
        # Sem isso a mescla apaga um fato verdadeiro: o canônico é escolhido por
        # volume de atuação em plenário, o que tende a favorecer o cadastro
        # ANTIGO (é nele que estão os votos apurados de legislaturas passadas),
        # enquanto o cadastro recente — o que carrega `ativo=True` e o mandato
        # em curso — costuma ser o absorvido. Observado ao vivo em Cascavel:
        # Aldonir Cabral e Alécio Espínola ficaram `ativo=False` apesar de terem
        # mandato até 2028, o que os sumiria de `GET /parlamentares?ativo=true`.
        #
        # Só promove para True; nunca rebaixa o canônico para False, porque
        # "algum cadastro da pessoa está ativo" é evidência de que a pessoa está
        # ativa, e o inverso não vale (um cadastro obsoleto inativo não prova
        # que a pessoa deixou o cargo).
        algum_ativo = session.scalar(
            select(func.bool_or(Parlamentar.ativo)).where(
                Parlamentar.id.in_([canonico_id, *duplicados])
            )
        )
        if algum_ativo:
            session.execute(
                update(Parlamentar.__table__)
                .where(Parlamentar.__table__.c.id == canonico_id)
                .values(ativo=True)
            )

        session.execute(
            update(Parlamentar.__table__)
            .where(Parlamentar.__table__.c.id.in_(duplicados))
            .values(ativo=False, mesclado_em_parlamentar_id=canonico_id)
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    plano.aplicado = True
    logger.warning(
        "Mescla aplicada: ids %s → id=%d (%r). %d registro(s) redirecionado(s), "
        "%d descartado(s) por colisão de chave natural, %d linha(s) de indicador "
        "removida(s) (rode `recalcular_indicadores` para reconstruí-las).",
        duplicados,
        canonico_id,
        plano.canonico_nome,
        plano.total_redirecionados,
        plano.total_descartados,
        plano.total_recalculaveis,
    )
    return plano


def listar_mesclados(session: Session, camara_id: int | None = None) -> list[tuple]:
    """Histórico de mesclas: `(duplicado, canônico)` por cadastro mesclado.

    É a trilha de auditoria da decisão humana — permite responder "para onde
    foram os registros do id 44?" muito depois do fato, e é o que um eventual
    desfazer usaria como ponto de partida.
    """
    Canonico = Parlamentar.__table__.alias("canonico")
    stmt = (
        select(
            Parlamentar.id,
            Parlamentar.nome_completo,
            Parlamentar.sapl_id_origem,
            Canonico.c.id,
            Canonico.c.nome_completo,
        )
        .join(Canonico, Parlamentar.mesclado_em_parlamentar_id == Canonico.c.id)
        .order_by(Canonico.c.nome_completo, Parlamentar.id)
    )
    if camara_id is not None:
        stmt = stmt.where(Parlamentar.camara_id == camara_id)
    return list(session.execute(stmt).all())
