"""contratos_pncp

Revision ID: 716145710131
Revises: 08117e11a29e
Create Date: 2026-08-04 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '716145710131'
down_revision: str | Sequence[str] | None = '08117e11a29e'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('contratos_pncp',
    sa.Column('id', sa.String(length=50), nullable=False),
    sa.Column('cnpj_fornecedor', sa.String(length=14), nullable=True),
    sa.Column('orgao', sa.String(length=100), nullable=True),
    sa.Column('objeto', sa.String(length=500), nullable=True),
    sa.Column('valor', sa.Numeric(precision=14, scale=2), nullable=True),
    sa.Column('modalidade', sa.String(length=50), nullable=True),
    sa.Column('data_publicacao', sa.Date(), nullable=True),
    sa.Column('atualizado_em', sa.DateTime(), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_contratos_pncp'))
    )
    op.create_index(op.f('ix_contratos_pncp_cnpj_fornecedor'), 'contratos_pncp', ['cnpj_fornecedor'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_contratos_pncp_cnpj_fornecedor'), table_name='contratos_pncp')
    op.drop_table('contratos_pncp')
