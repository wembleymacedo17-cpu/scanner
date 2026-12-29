"""cria tabelas lotes_reciclagem e itens_reciclagem_auditoria

Revision ID: 20261229_04
Revises: 20261229_03
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = '20261229_04'
down_revision = '20261229_03'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'lotes_reciclagem',
        sa.Column('id_lote', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('id_edital', sa.Integer(), nullable=False),
        sa.Column('executado_por', sa.String(length=255), nullable=False),
        sa.Column('executado_em', sa.DateTime(), nullable=False),
        sa.Column('total_registros', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('total_kits_liberados', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('status', sa.String(length=30), nullable=False, server_default='ATIVO'),
        sa.Column('observacao', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['id_edital'], ['editais.id_edital']),
        sa.PrimaryKeyConstraint('id_lote'),
    )
    op.create_index('ix_lotes_reciclagem_id_edital', 'lotes_reciclagem', ['id_edital'])
    op.create_index('ix_lotes_reciclagem_executado_em', 'lotes_reciclagem', ['executado_em'])
    op.create_index('ix_lotes_reciclagem_status', 'lotes_reciclagem', ['status'])

    op.create_table(
        'itens_reciclagem_auditoria',
        sa.Column('id_item', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('id_lote', sa.Integer(), nullable=False),
        sa.Column('tipo_publico', sa.String(length=30), nullable=False),
        sa.Column('id_inscricao', sa.Integer(), nullable=True),
        sa.Column('id_retirada', sa.Integer(), nullable=True),
        sa.Column('codigo_retirada', sa.String(length=36), nullable=True),
        sa.Column('cracha', sa.Integer(), nullable=False),
        sa.Column('nome_colaborador', sa.String(length=255), nullable=False),
        sa.Column('motivo_desligamento', sa.String(length=100), nullable=True),
        sa.Column('data_demissao', sa.Date(), nullable=True),
        sa.Column('snapshot_anterior_json', sa.JSON(), nullable=False),
        sa.Column('revertido', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('revertido_por', sa.String(length=255), nullable=True),
        sa.Column('revertido_em', sa.DateTime(), nullable=True),
        sa.Column('motivo_reversao', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['id_lote'], ['lotes_reciclagem.id_lote']),
        sa.PrimaryKeyConstraint('id_item'),
    )
    op.create_index('ix_itens_rec_id_lote', 'itens_reciclagem_auditoria', ['id_lote'])
    op.create_index('ix_itens_rec_id_inscricao', 'itens_reciclagem_auditoria', ['id_inscricao'])
    op.create_index('ix_itens_rec_id_retirada', 'itens_reciclagem_auditoria', ['id_retirada'])
    op.create_index('ix_itens_rec_codigo_retirada', 'itens_reciclagem_auditoria', ['codigo_retirada'])
    op.create_index('ix_itens_rec_cracha', 'itens_reciclagem_auditoria', ['cracha'])
    op.create_index('ix_itens_rec_revertido', 'itens_reciclagem_auditoria', ['revertido'])


def downgrade():
    op.drop_index('ix_itens_rec_revertido', table_name='itens_reciclagem_auditoria')
    op.drop_index('ix_itens_rec_cracha', table_name='itens_reciclagem_auditoria')
    op.drop_index('ix_itens_rec_codigo_retirada', table_name='itens_reciclagem_auditoria')
    op.drop_index('ix_itens_rec_id_retirada', table_name='itens_reciclagem_auditoria')
    op.drop_index('ix_itens_rec_id_inscricao', table_name='itens_reciclagem_auditoria')
    op.drop_index('ix_itens_rec_id_lote', table_name='itens_reciclagem_auditoria')
    op.drop_table('itens_reciclagem_auditoria')
    op.drop_index('ix_lotes_reciclagem_status', table_name='lotes_reciclagem')
    op.drop_index('ix_lotes_reciclagem_executado_em', table_name='lotes_reciclagem')
    op.drop_index('ix_lotes_reciclagem_id_edital', table_name='lotes_reciclagem')
    op.drop_table('lotes_reciclagem')