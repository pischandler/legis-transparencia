"""empresas_cnpj

Revision ID: e3c7d1ac331f
Revises: 43ba1c9f38e9
Create Date: 2026-08-04 21:11:28.518426

Cria `empresas_cnpj` (db/enriquecimento.py::EmpresaCnpj) — dados cadastrais
de CNPJ da Receita Federal (via minha-receita, harvester/receita/), hoje
usada para os doadores de campanha identificados por CNPJ em
`doacoes_campanha_tse`. Sem FK para `doacoes_campanha_tse` (vínculo lógico
por `cnpj` em claro, não por chave estrangeira — ver docstring de
`EmpresaCnpj`). Índice em `atualizado_em`: `harvester/receita/sync.py` filtra
por essa coluna para pular CNPJs sincronizados há menos de 30 dias.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e3c7d1ac331f'
down_revision: str | Sequence[str] | None = '43ba1c9f38e9'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'empresas_cnpj',
        sa.Column('cnpj', sa.String(length=14), nullable=False),
        sa.Column('razao_social', sa.String(length=200), nullable=True),
        sa.Column('nome_fantasia', sa.String(length=200), nullable=True),
        sa.Column('cnae_principal', sa.Integer(), nullable=True),
        sa.Column('situacao_cadastral', sa.String(length=40), nullable=True),
        sa.Column('data_abertura', sa.Date(), nullable=True),
        sa.Column(
            'atualizado_em',
            sa.DateTime(),
            server_default=sa.text('now()'),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint('cnpj', name=op.f('pk_empresas_cnpj')),
    )
    op.create_index(
        op.f('ix_empresas_cnpj_atualizado_em'),
        'empresas_cnpj',
        ['atualizado_em'],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_empresas_cnpj_atualizado_em'), table_name='empresas_cnpj')
    op.drop_table('empresas_cnpj')
