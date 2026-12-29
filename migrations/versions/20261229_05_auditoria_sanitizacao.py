"""cria tabela auditoria_sanitizacao para limpeza reversivel de orfaos e duplicados

Revision ID: 20261229_05
Revises: 20261229_04
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = '20261229_05'
down_revision = '20261229_04'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'auditoria_sanitizacao',
        sa.Column('id_auditoria', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('tipo_publico', sa.String(length=30), nullable=False),
        sa.Column('id_retirada', sa.Integer(), nullable=False),
        sa.Column('codigo_retirada', sa.String(length=36), nullable=True),
        sa.Column('cracha', sa.Integer(), nullable=False),
        sa.Column('tipo_inconsistencia', sa.String(length=40), nullable=False),
        sa.Column('origem_deteccao', sa.String(length=20), nullable=False, server_default='REGEX'),
        sa.Column('confianca', sa.Float(), nullable=True),
        sa.Column('justificativa', sa.Text(), nullable=True),
        sa.Column('snapshot_anterior_json', sa.JSON(), nullable=False),
        sa.Column('snapshot_novo_json', sa.JSON(), nullable=False),
        sa.Column('aplicado_por', sa.String(length=255), nullable=False),
        sa.Column('aplicado_em', sa.DateTime(), nullable=False),
        sa.Column('revertido', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('revertido_por', sa.String(length=255), nullable=True),
        sa.Column('revertido_em', sa.DateTime(), nullable=True),
        sa.Column('motivo_reversao', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id_auditoria'),
    )
    op.create_index('ix_aud_sanit_id_retirada', 'auditoria_sanitizacao', ['id_retirada'])
    op.create_index('ix_aud_sanit_codigo_retirada', 'auditoria_sanitizacao', ['codigo_retirada'])
    op.create_index('ix_aud_sanit_cracha', 'auditoria_sanitizacao', ['cracha'])
    op.create_index('ix_aud_sanit_tipo', 'auditoria_sanitizacao', ['tipo_inconsistencia'])
    op.create_index('ix_aud_sanit_aplicado_em', 'auditoria_sanitizacao', ['aplicado_em'])
    op.create_index('ix_aud_sanit_revertido', 'auditoria_sanitizacao', ['revertido'])


def downgrade():
    op.drop_index('ix_aud_sanit_revertido', table_name='auditoria_sanitizacao')
    op.drop_index('ix_aud_sanit_aplicado_em', table_name='auditoria_sanitizacao')
    op.drop_index('ix_aud_sanit_tipo', table_name='auditoria_sanitizacao')
    op.drop_index('ix_aud_sanit_cracha', table_name='auditoria_sanitizacao')
    op.drop_index('ix_aud_sanit_codigo_retirada', table_name='auditoria_sanitizacao')
    op.drop_index('ix_aud_sanit_id_retirada', table_name='auditoria_sanitizacao')
    op.drop_table('auditoria_sanitizacao')