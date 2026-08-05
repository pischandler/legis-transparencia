"""Tabelas de enriquecimento por fontes externas (Seção 8.3 do relatório técnico).

Diferente das tabelas núcleo (`db/models.py`, dados do SAPL), estas tabelas vêm
de fontes nacionais (TSE, Receita Federal, PNCP...). O cruzamento com
`parlamentares` é uma etapa própria, deliberadamente separada — TSE e SAPL não
compartilham identificador comum, e o schema não guarda CPF de parlamentar
(decisão de privacidade do projeto), então a ligação só pode ser por nome, que
é probabilística por natureza.

**Nenhum vínculo por nome é aplicado automaticamente.** Atribuir uma doação à
pessoa errada é um erro grave num produto de transparência, então a
similaridade (`db/vinculos.py`, via `rapidfuzz`) só *sugere*: grava candidatos
em `vinculos_parlamentar_tse_pendentes` com `status='pendente'`, e apenas a
confirmação humana preenche `doacoes_campanha_tse.parlamentar_id`.

- `doacoes_campanha_tse` — RF07/RF08, base do indicador `vinculo_doador_contratado`.
- `vinculos_parlamentar_tse_pendentes` — fila de revisão humana dos vínculos.
"""

from __future__ import annotations

import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.models import Base, Parlamentar

# Status possíveis de um vínculo candidato (ver VinculoParlamentarTsePendente).
STATUS_PENDENTE = "pendente"
STATUS_CONFIRMADO = "confirmado"
STATUS_REJEITADO = "rejeitado"
STATUS_VINCULO = (STATUS_PENDENTE, STATUS_CONFIRMADO, STATUS_REJEITADO)


class DoacaoCampanhaTse(Base):
    """Doação (receita) de campanha declarada ao TSE — recorte por UF/cargo/município.

    Fonte: `receitas_candidatos_<ano>_<UF>.csv` (TSE, prestação de contas
    eleitorais — ver `harvester/tse/client.py`). Não inclui doações cujo doador
    imediato é um repasse de partido/comitê (arquivo
    `receitas_candidatos_doador_originario_...`, que existe na fonte mas não é
    consumido aqui — ligar via `SQ_RECEITA` fica para quando o indicador
    `vinculo_doador_contratado` precisar do doador original, não do repassador).

    Não referencia `parlamentares` — o cruzamento (por nome, já que TSE e SAPL
    não compartilham um id comum) é uma etapa própria e posterior.

    Chave natural de idempotência: `(candidato_sq_candidato, sq_receita_origem,
    valor, data_doacao, descricao_receita)`. `SQ_RECEITA` sozinho **não** é
    único — o TSE reaproveita o mesmo `SQ_RECEITA` para itens de um mesmo
    recibo (ex.: doação em bens/serviços detalhada por item) e também como
    valor-sentinela `-1` em doações de "origem não identificada" (repetido
    entre candidatos distintos) — confirmado empiricamente no recorte de
    Cascavel/Vereador/2024 (176 de 3.461 linhas colidiam só em `SQ_RECEITA`).
    """

    __tablename__ = "doacoes_campanha_tse"
    __table_args__ = (
        UniqueConstraint(
            "candidato_sq_candidato",
            "sq_receita_origem",
            "valor",
            "data_doacao",
            "descricao_receita",
            name="uq_doacoes_campanha_tse_origem",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ano_eleicao: Mapped[int] = mapped_column(SmallInteger)
    candidato_sq_candidato: Mapped[int] = mapped_column(BigInteger, index=True)
    candidato_nome: Mapped[str] = mapped_column(String(200))
    cargo: Mapped[str] = mapped_column(String(40))

    # Preenchido **apenas** por confirmação humana de um vínculo (ver
    # `VinculoParlamentarTsePendente` e `db/vinculos.py::confirmar_vinculo`) —
    # nunca pelo harvester nem pelo cálculo de similaridade. Por isso
    # `parlamentar_id IS NOT NULL` é, por construção, o filtro de "vínculo
    # confirmado": qualquer consumidor público que faça join por esta coluna
    # já exclui automaticamente sugestões pendentes/rejeitadas.
    parlamentar_id: Mapped[int | None] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )

    # NULL quando o TSE não identifica o doador (sentinela "-1" na fonte —
    # "recursos de origem não identificada"), não uma falha de parsing.
    cnpj_cpf_doador: Mapped[str | None] = mapped_column(String(64), index=True)
    # Distingue o que está em `cnpj_cpf_doador`: 'CPF' = hash SHA-256 (64 hex,
    # ver db/privacy.py:hash_cpf); 'CNPJ' = 14 dígitos em claro; NULL = doador
    # não identificado. Sem isso, quem consome a coluna não tem como saber se
    # pode comparar em claro (CNPJ, para cruzar com PNCP/Receita) ou só via
    # hash (CPF) — ambiguidade perigosa pro cruzamento futuro.
    tipo_documento_doador: Mapped[str | None] = mapped_column(String(4))
    nome_doador: Mapped[str | None] = mapped_column(String(200))

    valor: Mapped[float] = mapped_column(Numeric(14, 2))
    data_doacao: Mapped[datetime.date | None] = mapped_column(Date)

    # Rastreabilidade até a origem (equivalente ao `sapl_id_origem` das tabelas
    # núcleo) — id do recibo/receita no TSE. Pode repetir entre linhas (ver
    # docstring da classe), por isso não é UNIQUE sozinho.
    sq_receita_origem: Mapped[int] = mapped_column(BigInteger, index=True)
    # Necessário para a chave de idempotência (recibos com múltiplos itens têm
    # o mesmo sq_receita_origem/valor/data mas descrições distintas).
    descricao_receita: Mapped[str | None] = mapped_column(Text)

    parlamentar: Mapped[Parlamentar | None] = relationship()


class VinculoParlamentarTsePendente(Base):
    """Sugestão de vínculo candidato-TSE ↔ parlamentar-SAPL, para revisão humana.

    Uma linha por par (candidato TSE, parlamentar sugerido) — o mesmo candidato
    pode ter várias sugestões concorrentes, justamente para que o revisor
    compare e escolha (ou rejeite todas). `score_similaridade` (0–100) vem do
    `rapidfuzz` sobre os nomes normalizados; é ordenação/triagem, **não**
    veredito: `db/vinculos.py` nunca confirma sozinho, independente do score.

    Duas travas de integridade no banco, porque o erro que elas evitam
    (atribuir doações à pessoa errada) é grave e silencioso:

    - `uq_vinculos_tse_candidato_parlamentar` — impede duplicar a mesma
      sugestão, tornando a geração idempotente.
    - `uq_vinculos_tse_um_confirmado_por_candidato` (índice UNIQUE **parcial**,
      só sobre `status='confirmado'`) — garante no nível do banco que um
      candidato TSE só pode estar confirmado para UM parlamentar. Sugestões
      pendentes/rejeitadas continuam podendo coexistir livremente.
    """

    __tablename__ = "vinculos_parlamentar_tse_pendentes"
    __table_args__ = (
        UniqueConstraint(
            "candidato_sq_candidato",
            "parlamentar_id",
            name="uq_vinculos_tse_candidato_parlamentar",
        ),
        CheckConstraint(
            "status IN ('pendente', 'confirmado', 'rejeitado')",
            name="status_valido",
        ),
        Index(
            "uq_vinculos_tse_um_confirmado_por_candidato",
            "candidato_sq_candidato",
            unique=True,
            postgresql_where=text("status = 'confirmado'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    candidato_sq_candidato: Mapped[int] = mapped_column(BigInteger, index=True)
    # Snapshot do nome como veio do TSE — o revisor precisa ver exatamente o
    # texto que gerou a sugestão, mesmo que as doações sejam reimportadas depois.
    candidato_nome: Mapped[str] = mapped_column(String(200))
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    # Qual campo do parlamentar deu o melhor score ('nome_completo' ou
    # 'nome_parlamentar') e o texto correspondente — sem isso o revisor não tem
    # como saber o que o algoritmo comparou de fato.
    parlamentar_nome_comparado: Mapped[str] = mapped_column(String(200))
    campo_comparado: Mapped[str] = mapped_column(String(20))
    score_similaridade: Mapped[float] = mapped_column(Numeric(5, 2))

    status: Mapped[str] = mapped_column(
        String(12), default=STATUS_PENDENTE, server_default=STATUS_PENDENTE, index=True
    )
    # Quem revisou e quando — auditabilidade da decisão humana (CLAUDE.md: todo
    # dado derivado referencia sua origem). NULL enquanto pendente.
    revisado_por: Mapped[str | None] = mapped_column(String(120))
    revisado_em: Mapped[datetime.datetime | None] = mapped_column(DateTime)
    observacao: Mapped[str | None] = mapped_column(Text)

    criado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now()
    )

    parlamentar: Mapped[Parlamentar] = relationship()
