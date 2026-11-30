"""Add Canamaniaco points and link them to PDV sales."""
from alembic import op
import sqlalchemy as sa

revision = "ff04d5e6f7a8"
down_revision = "ff03c4d5e6f7"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("usuarios", sa.Column("pontos", sa.Integer(), nullable=False, server_default="0"))
    with op.batch_alter_table("vendas") as batch:
        batch.add_column(sa.Column("canamaniaco_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_vendas_canamaniaco_id_usuarios", "usuarios", ["canamaniaco_id"], ["id"], ondelete="SET NULL")
        batch.add_column(sa.Column("pontos_resgatados", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("pontos_acumulados", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    with op.batch_alter_table("vendas") as batch:
        batch.drop_column("pontos_acumulados")
        batch.drop_column("pontos_resgatados")
        batch.drop_constraint("fk_vendas_canamaniaco_id_usuarios", type_="foreignkey")
        batch.drop_column("canamaniaco_id")
    op.drop_column("usuarios", "pontos")
