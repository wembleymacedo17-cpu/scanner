from alembic import op
import sqlalchemy as sa


revision = '20261229_01'
down_revision = '20261223_01'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'configuracoes_campanha',
        sa.Column(
            'permitir_inscricao_medicos',
            sa.Boolean(),
            nullable=False,
            server_default=sa.text('true'),
        ),
    )


def downgrade():
    op.drop_column('configuracoes_campanha', 'permitir_inscricao_medicos')