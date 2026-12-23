from alembic import op
import sqlalchemy as sa


revision = '20261222_01'
down_revision = '5b59a54006f7'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'editais',
        sa.Column('id_edital', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('codigo', sa.String(length=40), nullable=False),
        sa.Column('nome', sa.String(length=255), nullable=False),
        sa.Column('ciclo_ano', sa.Integer(), nullable=False),
        sa.Column('ano_escolar_referencia', sa.String(length=10), nullable=False, server_default='2027'),
        sa.Column('descricao', sa.Text(), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='RASCUNHO'),
        sa.Column('data_abertura', sa.DateTime(), nullable=True),
        sa.Column('data_fechamento', sa.DateTime(), nullable=True),
        sa.Column('criado_por', sa.String(length=255), nullable=True),
        sa.Column('criado_em', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint('id_edital'),
        sa.UniqueConstraint('codigo'),
    )
    op.create_index('ix_editais_codigo', 'editais', ['codigo'], unique=True)
    op.create_index('ix_editais_ciclo_ano', 'editais', ['ciclo_ano'], unique=False)
    op.create_index('ix_editais_status', 'editais', ['status'], unique=False)

    op.create_table(
        'configuracoes_campanha',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('id_edital_ativo', sa.Integer(), nullable=True),
        sa.Column('ciclo_ano', sa.Integer(), nullable=False, server_default='2026'),
        sa.Column('campanha_atual', sa.String(length=40), nullable=False, server_default='2026_ETAPA_3'),
        sa.Column('ano_escolar_referencia', sa.String(length=10), nullable=False, server_default='2027'),
        sa.Column('inscricoes_abertas', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('controlar_estoque_inscricao', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('usar_ia_automatica', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('mensagem_fechamento', sa.Text(), nullable=True),
        sa.Column('atualizado_por', sa.String(length=255), nullable=True),
        sa.Column('atualizado_em', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['id_edital_ativo'], ['editais.id_edital']),
        sa.PrimaryKeyConstraint('id'),
    )

    op.create_table(
        'colaboradores',
        sa.Column('cracha', sa.Integer(), nullable=False),
        sa.Column('nome', sa.String(length=255), nullable=False),
        sa.Column('cpf', sa.String(length=11), nullable=True),
        sa.Column('data_nascimento', sa.Date(), nullable=True),
        sa.Column('descricao_situacao', sa.String(length=100), nullable=True),
        sa.Column('id_cargo', sa.Integer(), nullable=True),
        sa.Column('titulo_reduzido_cargo', sa.String(length=255), nullable=True),
        sa.Column('titulo_centro_custo', sa.String(length=255), nullable=True),
        sa.Column('nome_filial', sa.String(length=255), nullable=True),
        sa.Column('data_demissao', sa.Date(), nullable=True),
        sa.Column('atualizado_em', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint('cracha'),
    )
    op.create_index('ix_colaboradores_cpf', 'colaboradores', ['cpf'], unique=False)

    op.create_table(
        'inscricoes_dependentes',
        sa.Column('id_inscricao', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('id_edital', sa.Integer(), nullable=False),
        sa.Column('id_colaborador', sa.Integer(), nullable=False),
        sa.Column('ciclo_ano', sa.Integer(), nullable=False),
        sa.Column('campanha', sa.String(length=40), nullable=False),
        sa.Column('nome_filho', sa.String(length=255), nullable=False),
        sa.Column('data_nascimento', sa.Date(), nullable=False),
        sa.Column('genero', sa.String(length=20), nullable=False),
        sa.Column('escolaridade', sa.String(length=50), nullable=False),
        sa.Column('ano_escola', sa.String(length=50), nullable=False),
        sa.Column('fluxo_documento', sa.String(length=40), nullable=False),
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
    op.create_index('ix_inscricoes_dependentes_id_edital', 'inscricoes_dependentes', ['id_edital'], unique=False)
    op.create_index('ix_inscricoes_dependentes_id_colaborador', 'inscricoes_dependentes', ['id_colaborador'], unique=False)
    op.create_index('ix_inscricoes_dependentes_ciclo_ano', 'inscricoes_dependentes', ['ciclo_ano'], unique=False)
    op.create_index('ix_inscricoes_dependentes_campanha', 'inscricoes_dependentes', ['campanha'], unique=False)
    op.create_index('ix_inscricoes_dependentes_status_validacao', 'inscricoes_dependentes', ['status_validacao'], unique=False)
    op.create_index(
        'idx_insc_dep_duplicidade',
        'inscricoes_dependentes',
        ['ciclo_ano', 'nome_filho', 'data_nascimento'],
        unique=False,
    )
    op.create_index(
        'idx_insc_dep_edital_status',
        'inscricoes_dependentes',
        ['id_edital', 'status_validacao'],
        unique=False,
    )

    op.create_table(
        'logs_auditoria_inscricao',
        sa.Column('id_log', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('id_edital', sa.Integer(), nullable=True),
        sa.Column('cracha', sa.Integer(), nullable=True),
        sa.Column('ip_origem', sa.String(length=50), nullable=True),
        sa.Column('acao', sa.String(length=60), nullable=False),
        sa.Column('detalhes', sa.Text(), nullable=True),
        sa.Column('criado_em', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['id_edital'], ['editais.id_edital']),
        sa.PrimaryKeyConstraint('id_log'),
    )
    op.create_index('ix_logs_auditoria_inscricao_id_edital', 'logs_auditoria_inscricao', ['id_edital'], unique=False)
    op.create_index('ix_logs_auditoria_inscricao_cracha', 'logs_auditoria_inscricao', ['cracha'], unique=False)
    op.create_index('ix_logs_auditoria_inscricao_acao', 'logs_auditoria_inscricao', ['acao'], unique=False)
    op.create_index('ix_logs_auditoria_inscricao_criado_em', 'logs_auditoria_inscricao', ['criado_em'], unique=False)

    op.add_column('retiradas_dependentes', sa.Column('id_edital', sa.Integer(), nullable=True))
    op.add_column(
        'retiradas_dependentes',
        sa.Column('origem_campanha', sa.String(length=40), nullable=True, server_default='2026_ETAPA_1'),
    )
    op.create_index('ix_retiradas_dependentes_id_edital', 'retiradas_dependentes', ['id_edital'], unique=False)
    op.create_index('ix_retiradas_dependentes_origem_campanha', 'retiradas_dependentes', ['origem_campanha'], unique=False)

    op.add_column('retiradas_jovens_aprendizes', sa.Column('id_edital', sa.Integer(), nullable=True))
    op.add_column(
        'retiradas_jovens_aprendizes',
        sa.Column('origem_campanha', sa.String(length=40), nullable=True, server_default='2026_ETAPA_1'),
    )
    op.create_index('ix_retiradas_jovens_aprendizes_id_edital', 'retiradas_jovens_aprendizes', ['id_edital'], unique=False)
    op.create_index('ix_retiradas_jovens_aprendizes_origem_campanha', 'retiradas_jovens_aprendizes', ['origem_campanha'], unique=False)

    op.add_column('estoque_kits', sa.Column('escolaridade', sa.String(length=50), nullable=True))
    op.create_index('ix_estoque_kits_escolaridade', 'estoque_kits', ['escolaridade'], unique=False)

    op.execute("""
        INSERT INTO editais (codigo, nome, ciclo_ano, ano_escolar_referencia, status, criado_por)
        VALUES ('2026_ETAPA_1', 'Kit Escolar 2026 — Etapa 1 (Legado)', 2026, '2027', 'ENCERRADO', 'sistema')
        ON CONFLICT (codigo) DO NOTHING;
    """)
    op.execute("""
        INSERT INTO editais (codigo, nome, ciclo_ano, ano_escolar_referencia, status, criado_por)
        VALUES ('2026_ETAPA_3', 'Kit Escolar 2026 — Etapa 3 (Remanescentes)', 2026, '2027', 'ATIVO', 'sistema')
        ON CONFLICT (codigo) DO NOTHING;
    """)
    op.execute("""
        UPDATE retiradas_dependentes
        SET id_edital = (SELECT id_edital FROM editais WHERE codigo = '2026_ETAPA_1'),
            origem_campanha = '2026_ETAPA_1'
        WHERE id_edital IS NULL;
    """)
    op.execute("""
        UPDATE retiradas_jovens_aprendizes
        SET id_edital = (SELECT id_edital FROM editais WHERE codigo = '2026_ETAPA_1'),
            origem_campanha = '2026_ETAPA_1'
        WHERE id_edital IS NULL;
    """)
    op.execute("""
        INSERT INTO configuracoes_campanha (
            id, id_edital_ativo, ciclo_ano, campanha_atual, ano_escolar_referencia,
            inscricoes_abertas, controlar_estoque_inscricao, usar_ia_automatica, atualizado_por
        )
        VALUES (
            1,
            (SELECT id_edital FROM editais WHERE codigo = '2026_ETAPA_3'),
            2026,
            '2026_ETAPA_3',
            '2027',
            false,
            true,
            true,
            'sistema'
        )
        ON CONFLICT (id) DO NOTHING;
    """)


def downgrade():
    op.drop_index('ix_estoque_kits_escolaridade', table_name='estoque_kits')
    op.drop_column('estoque_kits', 'escolaridade')

    op.drop_index('ix_retiradas_jovens_aprendizes_origem_campanha', table_name='retiradas_jovens_aprendizes')
    op.drop_index('ix_retiradas_jovens_aprendizes_id_edital', table_name='retiradas_jovens_aprendizes')
    op.drop_column('retiradas_jovens_aprendizes', 'origem_campanha')
    op.drop_column('retiradas_jovens_aprendizes', 'id_edital')

    op.drop_index('ix_retiradas_dependentes_origem_campanha', table_name='retiradas_dependentes')
    op.drop_index('ix_retiradas_dependentes_id_edital', table_name='retiradas_dependentes')
    op.drop_column('retiradas_dependentes', 'origem_campanha')
    op.drop_column('retiradas_dependentes', 'id_edital')

    op.drop_index('ix_logs_auditoria_inscricao_criado_em', table_name='logs_auditoria_inscricao')
    op.drop_index('ix_logs_auditoria_inscricao_acao', table_name='logs_auditoria_inscricao')
    op.drop_index('ix_logs_auditoria_inscricao_cracha', table_name='logs_auditoria_inscricao')
    op.drop_index('ix_logs_auditoria_inscricao_id_edital', table_name='logs_auditoria_inscricao')
    op.drop_table('logs_auditoria_inscricao')

    op.drop_index('idx_insc_dep_edital_status', table_name='inscricoes_dependentes')
    op.drop_index('idx_insc_dep_duplicidade', table_name='inscricoes_dependentes')
    op.drop_index('ix_inscricoes_dependentes_status_validacao', table_name='inscricoes_dependentes')
    op.drop_index('ix_inscricoes_dependentes_campanha', table_name='inscricoes_dependentes')
    op.drop_index('ix_inscricoes_dependentes_ciclo_ano', table_name='inscricoes_dependentes')
    op.drop_index('ix_inscricoes_dependentes_id_colaborador', table_name='inscricoes_dependentes')
    op.drop_index('ix_inscricoes_dependentes_id_edital', table_name='inscricoes_dependentes')
    op.drop_table('inscricoes_dependentes')

    op.drop_index('ix_colaboradores_cpf', table_name='colaboradores')
    op.drop_table('colaboradores')

    op.drop_table('configuracoes_campanha')

    op.drop_index('ix_editais_status', table_name='editais')
    op.drop_index('ix_editais_ciclo_ano', table_name='editais')
    op.drop_index('ix_editais_codigo', table_name='editais')
    op.drop_table('editais')