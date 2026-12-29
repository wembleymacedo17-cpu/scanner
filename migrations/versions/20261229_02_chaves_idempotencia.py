"""cria tabela chaves_idempotencia para controle DTL e resiliencia de rede

Revision ID: 20261229_02
Revises: 20261229_01
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = '20261229_02'
down_revision = '20261229_01'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'chaves_idempotencia',
        sa.Column('chave', sa.String(length=64), nullable=False),
        sa.Column('endpoint', sa.String(length=120), nullable=False),
        sa.Column('cracha', sa.Integer(), nullable=True),
        sa.Column('hash_payload', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='PROCESSANDO'),
        sa.Column('http_status', sa.Integer(), nullable=True),
        sa.Column('resposta_json', sa.JSON(), nullable=True),
        sa.Column('criado_em', sa.DateTime(), nullable=False),
        sa.Column('atualizado_em', sa.DateTime(), nullable=False),
        sa.Column('expira_em', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('chave'),
    )
    op.create_index('ix_chaves_idemp_endpoint', 'chaves_idempotencia', ['endpoint'])
    op.create_index('ix_chaves_idemp_cracha', 'chaves_idempotencia', ['cracha'])
    op.create_index('ix_chaves_idemp_status', 'chaves_idempotencia', ['status'])
    op.create_index('ix_chaves_idemp_expira_em', 'chaves_idempotencia', ['expira_em'])


def downgrade():
    op.drop_index('ix_chaves_idemp_expira_em', table_name='chaves_idempotencia')
    op.drop_index('ix_chaves_idemp_status', table_name='chaves_idempotencia')
    op.drop_index('ix_chaves_idemp_cracha', table_name='chaves_idempotencia')
    op.drop_index('ix_chaves_idemp_endpoint', table_name='chaves_idempotencia')
    op.drop_table('chaves_idempotencia')