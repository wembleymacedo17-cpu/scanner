"""adiciona fluxo transicao creche para educacao infantil e convites de excecao

Revision ID: 20261229_06
Revises: 20261229_05
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = '20261229_06'
down_revision = '20261229_05'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'convites_excecao_matricula',
        sa.Column('id_convite', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('id_edital', sa.Integer(), nullable=False),
        sa.Column('cracha', sa.Integer(), nullable=False),
        sa.Column('nome_dependente_previsto', sa.String(length=255), nullable=True),
        sa.Column('motivo', sa.String(length=255), nullable=True),
        sa.Column('codigo_convite', sa.String(length=32), nullable=False),
        sa.Column('usado', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('usado_em', sa.DateTime(), nullable=True),
        sa.Column('criado_por', sa.String(length=255), nullable=False),
        sa.Column('criado_em', sa.DateTime(), nullable=False),
        sa.Column('expira_em', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['id_edital'], ['editais.id_edital']),
        sa.PrimaryKeyConstraint('id_convite'),
        sa.UniqueConstraint('codigo_convite'),
    )
    op.create_index('ix_conv_exc_id_edital', 'convites_excecao_matricula', ['id_edital'])
    op.create_index('ix_conv_exc_cracha', 'convites_excecao_matricula', ['cracha'])
    op.create_index('ix_conv_exc_codigo', 'convites_excecao_matricula', ['codigo_convite'])
    op.create_index('ix_conv_exc_usado', 'convites_excecao_matricula', ['usado'])

    op.add_column('inscricoes_dependentes', sa.Column('condicao_especial', sa.String(length=40), nullable=True))
    op.add_column(
        'inscricoes_dependentes',
        sa.Column('exige_comprovante_balcao', sa.Boolean(), nullable=False, server_default=sa.text('false')),
    )
    op.add_column(
        'inscricoes_dependentes',
        sa.Column('aceite_termo_creche', sa.Boolean(), nullable=False, server_default=sa.text('false')),
    )
    op.add_column('inscricoes_dependentes', sa.Column('url_comprovante_balcao_s3', sa.Text(), nullable=True))
    op.add_column('inscricoes_dependentes', sa.Column('comprovante_conferido_por', sa.String(length=255), nullable=True))
    op.add_column('inscricoes_dependentes', sa.Column('comprovante_conferido_em', sa.DateTime(), nullable=True))
    op.create_index('ix_insc_dep_condicao_especial', 'inscricoes_dependentes', ['condicao_especial'])
    op.create_index('ix_insc_dep_exige_comp_balcao', 'inscricoes_dependentes', ['exige_comprovante_balcao'])


def downgrade():
    op.drop_index('ix_insc_dep_exige_comp_balcao', table_name='inscricoes_dependentes')
    op.drop_index('ix_insc_dep_condicao_especial', table_name='inscricoes_dependentes')
    op.drop_column('inscricoes_dependentes', 'comprovante_conferido_em')
    op.drop_column('inscricoes_dependentes', 'comprovante_conferido_por')
    op.drop_column('inscricoes_dependentes', 'url_comprovante_balcao_s3')
    op.drop_column('inscricoes_dependentes', 'aceite_termo_creche')
    op.drop_column('inscricoes_dependentes', 'exige_comprovante_balcao')
    op.drop_column('inscricoes_dependentes', 'condicao_especial')

    op.drop_index('ix_conv_exc_usado', table_name='convites_excecao_matricula')
    op.drop_index('ix_conv_exc_codigo', table_name='convites_excecao_matricula')
    op.drop_index('ix_conv_exc_cracha', table_name='convites_excecao_matricula')
    op.drop_index('ix_conv_exc_id_edital', table_name='convites_excecao_matricula')
    op.drop_table('convites_excecao_matricula')