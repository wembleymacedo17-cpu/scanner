from alembic import op
import sqlalchemy as sa


revision = '20261223_01'
down_revision = '20261222_01'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'inscricoes_jovens_aprendizes',
        sa.Column('id_inscricao', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('id_edital', sa.Integer(), nullable=False),
        sa.Column('id_colaborador', sa.Integer(), nullable=False),
        sa.Column('ciclo_ano', sa.Integer(), nullable=False),
        sa.Column('campanha', sa.String(length=40), nullable=False),
        sa.Column('nome_jovem', sa.String(length=255), nullable=False),
        sa.Column('cpf', sa.String(length=11), nullable=True),
        sa.Column('data_nascimento', sa.Date(), nullable=False),
        sa.Column('genero', sa.String(length=20), nullable=False),
        sa.Column('escolaridade', sa.String(length=50), nullable=False),
        sa.Column('ano_escola', sa.String(length=50), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=True),
        sa.Column('telefone', sa.String(length=50), nullable=True),
        sa.Column('modelo_kit_escolhido', sa.String(length=50), nullable=False),
        sa.Column('reservou_estoque', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('status_validacao', sa.String(length=30), nullable=False, server_default='PENDENTE_RH'),
        sa.Column('motivo_ia', sa.Text(), nullable=True),
        sa.Column('urls_documentos_s3', sa.JSON(), nullable=True),
        sa.Column('tentativas_validacao', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('aceite_ia', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('aceite_lgpd', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('aceite_variacao_kit', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('criado_em', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column('revisado_por', sa.String(length=255), nullable=True),
        sa.Column('revisado_em', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['id_edital'], ['editais.id_edital']),
        sa.PrimaryKeyConstraint('id_inscricao'),
    )
    op.create_index('ix_inscricoes_jovens_aprendizes_id_edital', 'inscricoes_jovens_aprendizes', ['id_edital'], unique=False)
    op.create_index('ix_inscricoes_jovens_aprendizes_id_colaborador', 'inscricoes_jovens_aprendizes', ['id_colaborador'], unique=False)
    op.create_index('ix_inscricoes_jovens_aprendizes_ciclo_ano', 'inscricoes_jovens_aprendizes', ['ciclo_ano'], unique=False)
    op.create_index('ix_inscricoes_jovens_aprendizes_campanha', 'inscricoes_jovens_aprendizes', ['campanha'], unique=False)
    op.create_index('ix_inscricoes_jovens_aprendizes_cpf', 'inscricoes_jovens_aprendizes', ['cpf'], unique=False)
    op.create_index('ix_inscricoes_jovens_aprendizes_status_validacao', 'inscricoes_jovens_aprendizes', ['status_validacao'], unique=False)
    op.create_index(
        'idx_insc_ja_duplicidade',
        'inscricoes_jovens_aprendizes',
        ['ciclo_ano', 'id_colaborador'],
        unique=False,
    )
    op.create_index(
        'idx_insc_ja_edital_status',
        'inscricoes_jovens_aprendizes',
        ['id_edital', 'status_validacao'],
        unique=False,
    )


def downgrade():
    op.drop_index('idx_insc_ja_edital_status', table_name='inscricoes_jovens_aprendizes')
    op.drop_index('idx_insc_ja_duplicidade', table_name='inscricoes_jovens_aprendizes')
    op.drop_index('ix_inscricoes_jovens_aprendizes_status_validacao', table_name='inscricoes_jovens_aprendizes')
    op.drop_index('ix_inscricoes_jovens_aprendizes_cpf', table_name='inscricoes_jovens_aprendizes')
    op.drop_index('ix_inscricoes_jovens_aprendizes_campanha', table_name='inscricoes_jovens_aprendizes')
    op.drop_index('ix_inscricoes_jovens_aprendizes_ciclo_ano', table_name='inscricoes_jovens_aprendizes')
    op.drop_index('ix_inscricoes_jovens_aprendizes_id_colaborador', table_name='inscricoes_jovens_aprendizes')
    op.drop_index('ix_inscricoes_jovens_aprendizes_id_edital', table_name='inscricoes_jovens_aprendizes')
    op.drop_table('inscricoes_jovens_aprendizes')