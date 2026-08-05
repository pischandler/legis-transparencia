"""Modelos SQLAlchemy das tabelas de enriquecimento (fontes externas).

Corresponde à Seção 8.3 do relatório técnico (`docs/relatorio-tecnico.md`) — dados de
fontes nacionais (TSE, Receita/CNPJ, PNCP, IBGE...) usados para cruzar com as tabelas
núcleo (`db/models.py`) e alimentar os indicadores derivados (`db/indicators.py`).

Diferente das tabelas núcleo, estas NÃO usam `sapl_id_origem` (o dado não vem do SAPL) —
cada fonte tem sua própria chave natural de upsert, documentada por tabela.
"""

from __future__ import annotations

import datetime

from sqlalchemy import Date, DateTime, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from db.models import Base


class ContratoPNCP(Base):
    """Contrato/empenho publicado no PNCP (Portal Nacional de Contratações Públicas).

    Fonte: `GET /api/consulta/v1/contratos` (base `https://pncp.gov.br/api/consulta`,
    ver `harvester/pncp/client.py` para o payload real observado). Escopo do MVP:
    contratos cujo órgão contratante é a Prefeitura ou a Câmara Municipal de Cascavel
    (filtro por `cnpjOrgao`, já que o endpoint de contratos não aceita o código IBGE do
    município diretamente — ver docstring do client).

    Chave natural de upsert: `id` = `numeroControlePNCP`, o identificador único do PNCP
    para o contrato (gerado pelo próprio portal, estável entre execuções).

    Cruza com `doacoes_campanha_tse.cnpj_doador` (via `cnpj_fornecedor`) para o
    indicador `vinculo_doador_contratado` (Seção 8.4).
    """

    __tablename__ = "contratos_pncp"

    # Chave natural do PNCP (numeroControlePNCP), não um id sequencial interno —
    # é isto que torna o upsert idempotente entre execuções do harvester.
    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    # Indexado: é a coluna usada nos cruzamentos por chave exata com
    # `doacoes_campanha_tse.cnpj_doador` (indicador `vinculo_doador_contratado`).
    cnpj_fornecedor: Mapped[str | None] = mapped_column(String(14), index=True)
    orgao: Mapped[str | None] = mapped_column(String(100))
    objeto: Mapped[str | None] = mapped_column(String(500))
    valor: Mapped[float | None] = mapped_column(Numeric(14, 2))
    # "Tipo de instrumento contratual" (Contrato, Ata de Registro de Preço, Convênio...),
    # NÃO a modalidade de licitação (Pregão, Dispensa...) — ver ressalva detalhada em
    # `harvester/pncp/client.py::_to_row`. Nome da coluna mantido conforme especificação
    # (Seção 8.3) para não exigir migração adicional se/quando a modalidade real da
    # licitação for enriquecida via join com `/v1/contratacoes` numa iteração futura.
    modalidade: Mapped[str | None] = mapped_column(String(50))
    data_publicacao: Mapped[datetime.date | None] = mapped_column(Date)
    atualizado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
