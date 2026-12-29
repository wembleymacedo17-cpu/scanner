"""cria tabela logs_sync_colaboradores para auditoria da carga Senior -> RDS

Revision ID: 20261229_03
Revises: 20261229_02
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = '20261229_03'
down_revision = '20261229_02'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'logs_sync_colaboradores',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('origem', sa.String(length=40), nullable=False),
        sa.Column('executado_por', sa.String(length=120), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('total_recebido', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('total_unicos', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('inseridos', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('atualizados', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('sem_alteracao', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('novos_desligados', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('desligados_com_pendencia', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('duracao_ms', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('metadados_json', sa.JSON(), nullable=True),
        sa.Column('erro_detalhe', sa.Text(), nullable=True),
        sa.Column('criado_em', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_logs_sync_colab_status', 'logs_sync_colaboradores', ['status'])
    op.create_index('ix_logs_sync_colab_criado_em', 'logs_sync_colaboradores', ['criado_em'])


def downgrade():
    op.drop_index('ix_logs_sync_colab_criado_em', table_name='logs_sync_colaboradores')
    op.drop_index('ix_logs_sync_colab_status', table_name='logs_sync_colaboradores')
    op.drop_table('logs_sync_colaboradores')