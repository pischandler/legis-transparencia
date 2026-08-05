"""parlamentar mesclado_em (deduplicação de cadastros do SAPL)

Adiciona `parlamentares.mesclado_em_parlamentar_id`, FK auto-referencial que
marca um cadastro como duplicata de outro (mesma pessoa, ids distintos no SAPL)
depois que seus registros foram repontados para o id canônico — ver
`db/duplicados.py`.

Também dá `server_default = true` a `parlamentares.ativo` e normaliza os NULLs
existentes: a coluna nasceu sem default, então linhas inseridas sem o campo
ficavam NULL e caíam fora tanto de `ativo = true` quanto de `ativo = false`,
o que atrapalha justamente a listagem de duplicatas (inativo passa a significar
"mesclado ou sem mandato em curso", nunca "não sei").

Revision ID: 7c1e5b9adf03
Revises: 08117e11a29e
Create Date: 2026-07-30 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7c1e5b9adf03"
down_revision: str | Sequence[str] | None = "08117e11a29e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "parlamentares",
        sa.Column("mesclado_em_parlamentar_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        op.f("ix_parlamentares_mesclado_em_parlamentar_id"),
        "parlamentares",
        ["mesclado_em_parlamentar_id"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_parlamentares_mesclado_em_parlamentar_id_parlamentares"),
        "parlamentares",
        "parlamentares",
        ["mesclado_em_parlamentar_id"],
        ["id"],
    )

    op.alter_column(
        "parlamentares",
        "ativo",
        existing_type=sa.Boolean(),
        server_default=sa.text("true"),
        existing_nullable=True,
    )
    op.execute("UPDATE parlamentares SET ativo = true WHERE ativo IS NULL")


def downgrade() -> None:
    """Downgrade schema."""
    op.alter_column(
        "parlamentares",
        "ativo",
        existing_type=sa.Boolean(),
        server_default=None,
        existing_nullable=True,
    )
    op.drop_constraint(
        op.f("fk_parlamentares_mesclado_em_parlamentar_id_parlamentares"),
        "parlamentares",
        type_="foreignkey",
    )
    op.drop_index(
        op.f("ix_parlamentares_mesclado_em_parlamentar_id"),
        table_name="parlamentares",
    )
    op.drop_column("parlamentares", "mesclado_em_parlamentar_id")
