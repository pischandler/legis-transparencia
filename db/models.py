"""Modelos SQLAlchemy das tabelas núcleo (dados legislativos normalizados).

Corresponde à Seção 8.1 e 8.2 do relatório técnico (`docs/relatorio-tecnico.md`),
grupo *tabelas núcleo*. As tabelas de enriquecimento (Seção 8.3) e de indicadores
derivados (Seção 8.4) NÃO são definidas aqui — entram em módulos próprios.

Convenções aplicadas (ver CLAUDE.md):
- Todo dado importado do SAPL preserva `sapl_id_origem` para rastreabilidade.
- Restrições UNIQUE sobre `sapl_id_origem` são escopadas pelo pai já resolvido
  (câmara, matéria, sessão), de modo que o upsert do harvester seja idempotente
  e o mesmo `sapl_id` possa coexistir entre câmaras diferentes (multi-tenant).
"""

from __future__ import annotations

import datetime

from sqlalchemy import (
    CHAR,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
)

# Convenção de nomes para constraints/índices — mantém as migrações do Alembic
# estáveis e legíveis, evitando nomes autogerados aleatórios.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# ---------------------------------------------------------------------------
# Estrutura institucional
# ---------------------------------------------------------------------------


class Municipio(Base):
    __tablename__ = "municipios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo_ibge: Mapped[str] = mapped_column(String(7), unique=True, index=True)
    nome: Mapped[str] = mapped_column(String(120))
    uf: Mapped[str] = mapped_column(CHAR(2))
    populacao_estimada: Mapped[int | None] = mapped_column(Integer)
    ano_populacao: Mapped[int | None] = mapped_column(SmallInteger)
    sistema_legislativo: Mapped[str | None] = mapped_column(String(30))
    url_fonte_primaria: Mapped[str | None] = mapped_column(Text)
    indice_completude: Mapped[float | None] = mapped_column(Numeric(5, 2))
    atualizado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    camaras: Mapped[list[CamaraMunicipal]] = relationship(
        back_populates="municipio", cascade="all, delete-orphan"
    )


class CamaraMunicipal(Base):
    __tablename__ = "camaras_municipais"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    municipio_id: Mapped[int] = mapped_column(
        ForeignKey("municipios.id"), unique=True, index=True
    )
    nome_oficial: Mapped[str] = mapped_column(String(200))
    numero_cadeiras_atual: Mapped[int | None] = mapped_column(SmallInteger)
    orgao_id_sapl: Mapped[int | None] = mapped_column(Integer)

    municipio: Mapped[Municipio] = relationship(back_populates="camaras")
    legislaturas: Mapped[list[Legislatura]] = relationship(
        back_populates="camara", cascade="all, delete-orphan"
    )
    parlamentares: Mapped[list[Parlamentar]] = relationship(
        back_populates="camara", cascade="all, delete-orphan"
    )
    materias: Mapped[list[MateriaLegislativa]] = relationship(
        back_populates="camara", cascade="all, delete-orphan"
    )
    comissoes: Mapped[list[Comissao]] = relationship(
        back_populates="camara", cascade="all, delete-orphan"
    )
    normas: Mapped[list[NormaJuridica]] = relationship(
        back_populates="camara", cascade="all, delete-orphan"
    )
    sessoes: Mapped[list[SessaoPlenaria]] = relationship(
        back_populates="camara", cascade="all, delete-orphan"
    )


class Legislatura(Base):
    __tablename__ = "legislaturas"
    __table_args__ = (
        UniqueConstraint("camara_id", "sapl_id_origem", name="uq_legislaturas_camara_sapl"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    numero: Mapped[int] = mapped_column(SmallInteger)
    data_inicio: Mapped[datetime.date | None] = mapped_column(Date)
    data_fim: Mapped[datetime.date | None] = mapped_column(Date)

    camara: Mapped[CamaraMunicipal] = relationship(back_populates="legislaturas")
    mandatos: Mapped[list[Mandato]] = relationship(
        back_populates="legislatura", cascade="all, delete-orphan"
    )
    sessoes: Mapped[list[SessaoPlenaria]] = relationship(
        back_populates="legislatura"
    )


class Partido(Base):
    __tablename__ = "partidos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sigla: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    nome_completo: Mapped[str | None] = mapped_column(String(200))

    mandatos: Mapped[list[Mandato]] = relationship(back_populates="partido")


class Parlamentar(Base):
    """Parlamentar, na granularidade do **cadastro** do SAPL — não da pessoa.

    A distinção importa: instâncias SAPL contêm a mesma pessoa cadastrada mais
    de uma vez, com ids distintos e o mesmo `nome_completo` (em Cascavel,
    "Aldonir Cabral" aparece nos ids 1 e 44). Sem tratamento, cada cadastro
    carrega um pedaço do histórico e todo indicador por parlamentar sai
    subestimado para os dois ids.

    Unificar cadastros é decisão humana (nomes iguais também podem ser
    homônimos reais), aplicada por `scripts/duplicados_parlamentares.py` sobre a
    lógica de `db/duplicados.py`. O resultado fica em
    `mesclado_em_parlamentar_id`.
    """

    __tablename__ = "parlamentares"
    __table_args__ = (
        UniqueConstraint(
            "camara_id", "sapl_id_origem", name="uq_parlamentares_camara_sapl"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    nome_completo: Mapped[str] = mapped_column(String(200))
    nome_parlamentar: Mapped[str | None] = mapped_column(String(120))
    sexo: Mapped[str | None] = mapped_column(CHAR(1))
    email: Mapped[str | None] = mapped_column(String(150))
    # Espelha o "mandato em curso" do SAPL e é **reescrito a cada
    # sincronização**. Por isso não serve como registro durável de "este
    # cadastro foi mesclado": a mescla zera `ativo` por conveniência de
    # listagem, mas a fonte de verdade é `mesclado_em_parlamentar_id`.
    ativo: Mapped[bool | None] = mapped_column(Boolean, default=True, server_default=text("true"))
    # Não-nulo ⇒ este cadastro é duplicata de outro (mesma pessoa) e já teve
    # seus registros repontados para o id canônico. Preenchido **somente** por
    # confirmação humana em `scripts/duplicados_parlamentares.py`, nunca pelo
    # harvester. É o que torna a mescla auditável (para onde foram os votos
    # deste id?) e o que permite ao harvester redirecionar dados novos na
    # coleta seguinte, em vez de ressuscitar a duplicata.
    mesclado_em_parlamentar_id: Mapped[int | None] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    url_foto: Mapped[str | None] = mapped_column(Text)

    camara: Mapped[CamaraMunicipal] = relationship(back_populates="parlamentares")
    mesclado_em: Mapped[Parlamentar | None] = relationship(
        back_populates="duplicatas", remote_side=[id]
    )
    duplicatas: Mapped[list[Parlamentar]] = relationship(back_populates="mesclado_em")
    mandatos: Mapped[list[Mandato]] = relationship(
        back_populates="parlamentar", cascade="all, delete-orphan"
    )
    filiacoes: Mapped[list[FiliacaoPartidaria]] = relationship(
        back_populates="parlamentar", cascade="all, delete-orphan"
    )
    autorias: Mapped[list[Autoria]] = relationship(back_populates="parlamentar")
    votos: Mapped[list[VotoNominal]] = relationship(back_populates="parlamentar")
    presencas: Mapped[list[Presenca]] = relationship(back_populates="parlamentar")
    presencas_ordem_dia: Mapped[list[PresencaOrdemDia]] = relationship(
        back_populates="parlamentar"
    )


class Mandato(Base):
    __tablename__ = "mandatos"
    __table_args__ = (
        UniqueConstraint(
            "parlamentar_id", "legislatura_id", name="uq_mandatos_parlamentar_legislatura"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    legislatura_id: Mapped[int] = mapped_column(
        ForeignKey("legislaturas.id"), index=True
    )
    partido_id: Mapped[int | None] = mapped_column(
        ForeignKey("partidos.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    votos_recebidos: Mapped[int | None] = mapped_column(Integer)
    condicao: Mapped[str | None] = mapped_column(String(30))
    situacao: Mapped[str | None] = mapped_column(String(30))
    # Período efetivo do mandato em si — mais preciso que o período da
    # legislatura (`legislaturas.data_inicio/data_fim`) para escopar cálculos
    # como % de presença: um suplente que só assumiu a cadeira por parte da
    # legislatura, ou um titular que saiu antes do fim dela, têm aqui o
    # período real, não o da legislatura inteira. Nulo quando o SAPL não
    # informa (fallback para o período da legislatura nesse caso).
    data_inicio_mandato: Mapped[datetime.date | None] = mapped_column(Date)
    data_fim_mandato: Mapped[datetime.date | None] = mapped_column(Date)

    parlamentar: Mapped[Parlamentar] = relationship(back_populates="mandatos")
    legislatura: Mapped[Legislatura] = relationship(back_populates="mandatos")
    partido: Mapped[Partido | None] = relationship(back_populates="mandatos")


class FiliacaoPartidaria(Base):
    """Histórico de filiação partidária de um parlamentar ao longo do tempo.

    Distinta de `Mandato` (que é vínculo com uma legislatura): uma filiação é o
    período em que o parlamentar pertenceu a um partido, começando em `data` e
    terminando em `data_desfiliacao` — nula quando a filiação ainda está vigente.
    Um parlamentar pode ter várias filiações sucessivas (trocas de partido) que
    não correspondem uma-a-uma a legislaturas, por isso não cabem em `mandatos`.
    """

    __tablename__ = "filiacoes_partidarias"
    __table_args__ = (
        UniqueConstraint(
            "parlamentar_id",
            "sapl_id_origem",
            name="uq_filiacoes_partidarias_parlamentar_sapl",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    partido_id: Mapped[int | None] = mapped_column(
        ForeignKey("partidos.id"), index=True
    )
    sapl_id_origem: Mapped[int] = mapped_column(Integer)
    data: Mapped[datetime.date | None] = mapped_column(Date)
    data_desfiliacao: Mapped[datetime.date | None] = mapped_column(Date)

    parlamentar: Mapped[Parlamentar] = relationship(back_populates="filiacoes")
    partido: Mapped[Partido | None] = relationship()


# ---------------------------------------------------------------------------
# Matérias legislativas e tramitação
# ---------------------------------------------------------------------------


class MateriaLegislativa(Base):
    __tablename__ = "materias_legislativas"
    __table_args__ = (
        UniqueConstraint(
            "camara_id", "sapl_id_origem", name="uq_materias_camara_sapl"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    tipo: Mapped[str | None] = mapped_column(String(40))
    numero: Mapped[int | None] = mapped_column(Integer)
    ano: Mapped[int | None] = mapped_column(SmallInteger)
    ementa: Mapped[str | None] = mapped_column(Text)
    indexacao: Mapped[str | None] = mapped_column(Text)
    tema_classificado: Mapped[str | None] = mapped_column(String(60))
    data_apresentacao: Mapped[datetime.date | None] = mapped_column(Date)
    situacao_atual: Mapped[str | None] = mapped_column(String(60))
    url_texto_original: Mapped[str | None] = mapped_column(Text)

    camara: Mapped[CamaraMunicipal] = relationship(back_populates="materias")
    autorias: Mapped[list[Autoria]] = relationship(
        back_populates="materia", cascade="all, delete-orphan"
    )
    tramitacoes: Mapped[list[Tramitacao]] = relationship(
        back_populates="materia", cascade="all, delete-orphan"
    )
    pareceres: Mapped[list[Parecer]] = relationship(
        back_populates="materia", cascade="all, delete-orphan"
    )
    votacoes: Mapped[list[Votacao]] = relationship(back_populates="materia")
    normas: Mapped[list[NormaJuridica]] = relationship(back_populates="materia")


class Autoria(Base):
    __tablename__ = "autorias"
    __table_args__ = (
        # Escopado por materia_id (já escopada por câmara via
        # MateriaLegislativa.camara_id) em vez de globalmente, seguindo o
        # mesmo padrão de `votacoes` (sessao_id, sapl_id_origem): o id de
        # autoria só é único dentro da instância SAPL de origem, e mais de
        # uma câmara será sincronizada a partir da Fase 2 em diante.
        UniqueConstraint(
            "materia_id", "sapl_id_origem", name="uq_autorias_materia_sapl_id_origem"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    materia_id: Mapped[int] = mapped_column(
        ForeignKey("materias_legislativas.id"), index=True
    )
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    sapl_id_origem: Mapped[int] = mapped_column(Integer)
    tipo_participacao: Mapped[str | None] = mapped_column(String(30))

    materia: Mapped[MateriaLegislativa] = relationship(back_populates="autorias")
    parlamentar: Mapped[Parlamentar] = relationship(back_populates="autorias")


class Tramitacao(Base):
    __tablename__ = "tramitacoes"
    __table_args__ = (
        UniqueConstraint(
            "materia_id", "sapl_id_origem", name="uq_tramitacoes_materia_sapl"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    materia_id: Mapped[int] = mapped_column(
        ForeignKey("materias_legislativas.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    data: Mapped[datetime.date | None] = mapped_column(Date)
    unidade_local: Mapped[str | None] = mapped_column(String(200))
    status_descricao: Mapped[str | None] = mapped_column(Text)

    materia: Mapped[MateriaLegislativa] = relationship(back_populates="tramitacoes")


class Comissao(Base):
    __tablename__ = "comissoes"
    __table_args__ = (
        UniqueConstraint(
            "camara_id", "sapl_id_origem", name="uq_comissoes_camara_sapl"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    nome: Mapped[str] = mapped_column(String(200))
    tipo: Mapped[str | None] = mapped_column(String(40))
    ativa: Mapped[bool | None] = mapped_column(Boolean, default=True)

    camara: Mapped[CamaraMunicipal] = relationship(back_populates="comissoes")
    pareceres: Mapped[list[Parecer]] = relationship(back_populates="comissao")


class Parecer(Base):
    __tablename__ = "pareceres"
    __table_args__ = (
        UniqueConstraint(
            "materia_id", "sapl_id_origem", name="uq_pareceres_materia_sapl"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    materia_id: Mapped[int] = mapped_column(
        ForeignKey("materias_legislativas.id"), index=True
    )
    comissao_id: Mapped[int | None] = mapped_column(
        ForeignKey("comissoes.id"), index=True
    )
    parlamentar_id: Mapped[int | None] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    tipo_parecer: Mapped[str | None] = mapped_column(String(40))
    resultado: Mapped[str | None] = mapped_column(String(40))
    data: Mapped[datetime.date | None] = mapped_column(Date)

    materia: Mapped[MateriaLegislativa] = relationship(back_populates="pareceres")
    comissao: Mapped[Comissao | None] = relationship(back_populates="pareceres")
    parlamentar: Mapped[Parlamentar | None] = relationship()


class NormaJuridica(Base):
    """Norma jurídica promulgada (lei, decreto legislativo, resolução etc.).

    O resultado normativo de uma matéria que tramitou e foi aprovada — a "saída"
    do processo legislativo, distinta da matéria (a "entrada"/proposta). O
    vínculo com a matéria de origem é `materia_id` (campo `materia` no payload do
    SAPL), **nulo** para normas sem projeto de origem registrado (ex.: decretos
    administrativos). Escopada por câmara como as demais tabelas núcleo, para
    upsert idempotente por `(camara_id, sapl_id_origem)` e coexistência
    multi-câmara na Fase 2.

    `tipo` cobre Lei Ordinária, Lei Complementar, Decreto Legislativo, Resolução
    e Emenda à Lei Orgânica — apesar do indicador derivado
    `total_leis_promulgadas` usar "leis" no nome, ele conta qualquer norma aqui.
    """

    __tablename__ = "normas_juridicas"
    __table_args__ = (
        UniqueConstraint(
            "camara_id", "sapl_id_origem", name="uq_normas_camara_sapl"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), index=True
    )
    materia_id: Mapped[int | None] = mapped_column(
        ForeignKey("materias_legislativas.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    tipo: Mapped[str | None] = mapped_column(String(40))
    # `numero` é string na origem ("203", "7.963", às vezes com complemento) —
    # preservado como texto para não perder formatação nem introduzir conversão
    # lossy (ao contrário de `materias_legislativas.numero`, que é inteiro puro).
    numero: Mapped[str | None] = mapped_column(String(20))
    ano: Mapped[int | None] = mapped_column(SmallInteger)
    data: Mapped[datetime.date | None] = mapped_column(Date)
    ementa: Mapped[str | None] = mapped_column(Text)
    url_texto_integral: Mapped[str | None] = mapped_column(Text)

    camara: Mapped[CamaraMunicipal] = relationship(back_populates="normas")
    materia: Mapped[MateriaLegislativa | None] = relationship(
        back_populates="normas"
    )


# ---------------------------------------------------------------------------
# Sessões plenárias, presença e votações
# ---------------------------------------------------------------------------


class SessaoPlenaria(Base):
    __tablename__ = "sessoes_plenarias"
    __table_args__ = (
        UniqueConstraint(
            "camara_id", "sapl_id_origem", name="uq_sessoes_camara_sapl"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camara_id: Mapped[int] = mapped_column(
        ForeignKey("camaras_municipais.id"), index=True
    )
    legislatura_id: Mapped[int | None] = mapped_column(
        ForeignKey("legislaturas.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    data: Mapped[datetime.date | None] = mapped_column(Date)
    tipo_sessao: Mapped[str | None] = mapped_column(String(40))

    camara: Mapped[CamaraMunicipal] = relationship(back_populates="sessoes")
    legislatura: Mapped[Legislatura | None] = relationship(back_populates="sessoes")
    presencas: Mapped[list[Presenca]] = relationship(
        back_populates="sessao", cascade="all, delete-orphan"
    )
    presencas_ordem_dia: Mapped[list[PresencaOrdemDia]] = relationship(
        back_populates="sessao", cascade="all, delete-orphan"
    )
    votacoes: Mapped[list[Votacao]] = relationship(back_populates="sessao")


class Presenca(Base):
    __tablename__ = "presencas"
    __table_args__ = (
        UniqueConstraint(
            "sessao_id", "parlamentar_id", name="uq_presencas_sessao_parlamentar"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sessao_id: Mapped[int] = mapped_column(
        ForeignKey("sessoes_plenarias.id"), index=True
    )
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    presente: Mapped[bool | None] = mapped_column(Boolean)
    justificativa: Mapped[str | None] = mapped_column(Text)

    sessao: Mapped[SessaoPlenaria] = relationship(back_populates="presencas")
    parlamentar: Mapped[Parlamentar] = relationship(back_populates="presencas")


class PresencaOrdemDia(Base):
    """Presença do parlamentar **na ordem do dia** de uma sessão.

    Mais granular que `Presenca` (presença na sessão como um todo): a ordem do
    dia é o momento em que as votações acontecem, então estar presente aqui é
    "esteve na hora de votar", não apenas "compareceu à sessão". São conceitos
    distintos e convivem — daí uma tabela separada, não uma coluna em
    `presencas`. Origem: endpoint `sessao/presencaordemdia` do SAPL, que, como
    `sessaoplenariapresenca`, só lista comparecimentos (não há linha para
    ausência), então cada linha sincronizada implica presença confirmada.
    """

    __tablename__ = "presencas_ordem_dia"
    __table_args__ = (
        UniqueConstraint(
            "sessao_id",
            "parlamentar_id",
            name="uq_presencas_ordem_dia_sessao_parlamentar",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sessao_id: Mapped[int] = mapped_column(
        ForeignKey("sessoes_plenarias.id"), index=True
    )
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    presente: Mapped[bool | None] = mapped_column(Boolean)

    sessao: Mapped[SessaoPlenaria] = relationship(
        back_populates="presencas_ordem_dia"
    )
    parlamentar: Mapped[Parlamentar] = relationship(
        back_populates="presencas_ordem_dia"
    )


class Votacao(Base):
    __tablename__ = "votacoes"
    __table_args__ = (
        UniqueConstraint(
            "sessao_id", "sapl_id_origem", name="uq_votacoes_sessao_sapl"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    materia_id: Mapped[int | None] = mapped_column(
        ForeignKey("materias_legislativas.id"), index=True
    )
    sessao_id: Mapped[int | None] = mapped_column(
        ForeignKey("sessoes_plenarias.id"), index=True
    )
    sapl_id_origem: Mapped[int | None] = mapped_column(Integer)
    data_hora: Mapped[datetime.datetime | None] = mapped_column(DateTime)
    tipo: Mapped[str | None] = mapped_column(String(20))
    resultado: Mapped[str | None] = mapped_column(String(30))
    votos_sim: Mapped[int | None] = mapped_column(SmallInteger)
    votos_nao: Mapped[int | None] = mapped_column(SmallInteger)
    abstencoes: Mapped[int | None] = mapped_column(SmallInteger)

    materia: Mapped[MateriaLegislativa | None] = relationship(
        back_populates="votacoes"
    )
    sessao: Mapped[SessaoPlenaria | None] = relationship(back_populates="votacoes")
    votos_nominais: Mapped[list[VotoNominal]] = relationship(
        back_populates="votacao", cascade="all, delete-orphan"
    )


class VotoNominal(Base):
    __tablename__ = "votos_nominais"
    __table_args__ = (
        UniqueConstraint(
            "votacao_id", "parlamentar_id", name="uq_votos_nominais_votacao_parlamentar"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    votacao_id: Mapped[int] = mapped_column(
        ForeignKey("votacoes.id"), index=True
    )
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    voto: Mapped[str | None] = mapped_column(String(15))

    votacao: Mapped[Votacao] = relationship(back_populates="votos_nominais")
    parlamentar: Mapped[Parlamentar] = relationship(back_populates="votos")
