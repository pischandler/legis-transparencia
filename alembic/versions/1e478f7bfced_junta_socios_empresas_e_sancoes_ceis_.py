"""junta socios_empresas e sancoes_ceis_cnep (desenvolvidas em paralelo)

Revision ID: 1e478f7bfced
Revises: 2648609220c8, a6d1ee089b5d
Create Date: 2026-08-05 19:35:20.608392

"""
from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = '1e478f7bfced'
down_revision: str | Sequence[str] | None = ('2648609220c8', 'a6d1ee089b5d')
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""


def downgrade() -> None:
    """Downgrade schema."""
