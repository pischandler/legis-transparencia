"""sancoes_ceis_cnep

Revision ID: a6d1ee089b5d
Revises: 716145710131
Create Date: 2026-08-05 19:30:00.000000

Cria `sancoes_ceis_cnep` (db/enriquecimento.py::SancaoCeisCnep) — sanções de
empresas no CEIS (Cadastro de Empresas Inidôneas e Suspensas) e no CNEP
(Cadastro Nacional de Empresas Punidas), Portal da Transparência (CGU), via
`harvester/ceis_cnep/`. Usada para o cross-match por CNPJ contra
`empresas_cnpj` (os doadores de campanha identificados por CNPJ).

Chave natural de upsert: `(cadastro, id_origem)` — ver docstring do modelo
para por que essa combinação (não o CNPJ) identifica uma sanção de forma
única. Índice em `cnpj`: é a coluna usada no cross-match declarativo com
`empresas_cnpj.cnpj` (`harvester/ceis_cnep/sync.py::cruzar_sancoes_doadores`).

NÃO aplicada no banco de desenvolvimento compartilhado por este agente — ver
instruções da tarefa (Postgres compartilhado entre agentes rodando em
paralelo).
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a6d1ee089b5d'
down_revision: str | Sequence[str] | None = '716145710131'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'sancoes_ceis_cnep',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('cadastro', sa.String(length=4), nullable=False),
        sa.Column('id_origem', sa.BigInteger(), nullable=False),
        sa.Column('cnpj', sa.String(length=14), nullable=False),
        sa.Column('razao_social', sa.String(length=200), nullable=True),
        sa.Column('tipo_sancao', sa.String(length=200), nullable=True),
        sa.Column('orgao_sancionador', sa.String(length=200), nullable=True),
        sa.Column('data_inicio', sa.Date(), nullable=True),
        sa.Column('data_fim', sa.Date(), nullable=True),
        sa.Column('fundamentacao_legal', sa.Text(), nullable=True),
        sa.Column(
            'atualizado_em',
            sa.DateTime(),
            server_default=sa.text('now()'),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_sancoes_ceis_cnep')),
        sa.UniqueConstraint(
            'cadastro', 'id_origem', name='uq_sancoes_ceis_cnep_origem'
        ),
    )
    op.create_index(
        op.f('ix_sancoes_ceis_cnep_atualizado_em'),
        'sancoes_ceis_cnep',
        ['atualizado_em'],
        unique=False,
    )
    op.create_index(
        op.f('ix_sancoes_ceis_cnep_cnpj'),
        'sancoes_ceis_cnep',
        ['cnpj'],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_sancoes_ceis_cnep_cnpj'), table_name='sancoes_ceis_cnep')
    op.drop_index(op.f('ix_sancoes_ceis_cnep_atualizado_em'), table_name='sancoes_ceis_cnep')
    op.drop_table('sancoes_ceis_cnep')
