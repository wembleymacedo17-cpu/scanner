from alembic import op
import sqlalchemy as sa
import json


revision = '20261226_01'
down_revision = '20261222_01'
branch_labels = None
depends_on = None

PERMISSOES_ADMIN = [
    'entrega.buscar',
    'entrega.qrcode',
    'historico.proprio',
    'historico.gerenciar',
    'dashboard.ver',
    'estoque.ver',
    'estoque.gerenciar',
    'revisao_rh.acessar',
    'acessos.gerenciar',
    'config.global',
]

PERMISSOES_OPERADOR = [
    'entrega.buscar',
    'entrega.qrcode',
    'historico.proprio',
]


def upgrade():
    op.create_table(
        'perfis_acesso',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('codigo', sa.String(length=40), nullable=False),
        sa.Column('nome', sa.String(length=80), nullable=False),
        sa.Column('descricao', sa.String(length=255), nullable=True),
        sa.Column('permissoes', sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column('is_superadmin', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('is_sistema', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('ativo', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('criado_em', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column('atualizado_em', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('codigo'),
    )
    op.create_index('ix_perfis_acesso_codigo', 'perfis_acesso', ['codigo'], unique=True)

    op.create_table(
        'convites_acesso',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('codigo_ativacao', sa.String(length=16), nullable=False),
        sa.Column('cracha', sa.Integer(), nullable=False),
        sa.Column('nome_convidado', sa.String(length=255), nullable=False),
        sa.Column('email_destino', sa.String(length=255), nullable=False),
        sa.Column('perfil_id', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='DISPONIVEL'),
        sa.Column('expira_em', sa.DateTime(), nullable=False),
        sa.Column('criado_por_id', sa.Integer(), nullable=True),
        sa.Column('utilizado_em', sa.DateTime(), nullable=True),
        sa.Column('criado_em', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['perfil_id'], ['perfis_acesso.id']),
        sa.ForeignKeyConstraint(['criado_por_id'], ['usuarios.id_usuario']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('codigo_ativacao'),
    )
    op.create_index('ix_convites_acesso_codigo_ativacao', 'convites_acesso', ['codigo_ativacao'], unique=True)
    op.create_index('ix_convites_acesso_cracha', 'convites_acesso', ['cracha'], unique=False)
    op.create_index('ix_convites_acesso_email_destino', 'convites_acesso', ['email_destino'], unique=False)
    op.create_index('ix_convites_acesso_perfil_id', 'convites_acesso', ['perfil_id'], unique=False)
    op.create_index('ix_convites_acesso_status', 'convites_acesso', ['status'], unique=False)

    op.add_column('usuarios', sa.Column('cracha', sa.Integer(), nullable=True))
    op.add_column('usuarios', sa.Column('perfil_id', sa.Integer(), nullable=True))
    op.create_index('ix_usuarios_cracha', 'usuarios', ['cracha'], unique=False)
    op.create_index('ix_usuarios_perfil_id', 'usuarios', ['perfil_id'], unique=False)
    op.create_foreign_key(
        'fk_usuarios_perfil_acesso',
        'usuarios',
        'perfis_acesso',
        ['perfil_id'],
        ['id'],
    )

    perms_admin_json = json.dumps(PERMISSOES_ADMIN)
    perms_op_json = json.dumps(PERMISSOES_OPERADOR)

    op.execute(f"""
        INSERT INTO perfis_acesso (codigo, nome, descricao, permissoes, is_superadmin, is_sistema, ativo)
        VALUES
            ('SUPERADMIN', 'Superadmin (Master)', 'Acesso irrestrito e protegido pelo sistema.', '{perms_admin_json}'::json, true, true, true),
            ('ADMIN', 'Administrador', 'Acesso completo a gestão, estoque, dashboard, revisão RH e configurações.', '{perms_admin_json}'::json, false, true, true),
            ('OPERADOR', 'Operador de Balcão', 'Acesso à busca manual, leitura de QR Code e histórico próprio.', '{perms_op_json}'::json, false, true, true)
        ON CONFLICT (codigo) DO NOTHING;
    """)

    op.execute("""
        UPDATE usuarios
        SET perfil_id = (SELECT id FROM perfis_acesso WHERE codigo = 'SUPERADMIN')
        WHERE LOWER(email) = 'admin@funfarme.com.br' AND perfil_id IS NULL;
    """)
    op.execute("""
        UPDATE usuarios
        SET perfil_id = (SELECT id FROM perfis_acesso WHERE codigo = 'ADMIN')
        WHERE UPPER(perfil) = 'ADMIN' AND perfil_id IS NULL;
    """)
    op.execute("""
        UPDATE usuarios
        SET perfil_id = (SELECT id FROM perfis_acesso WHERE codigo = 'OPERADOR')
        WHERE perfil_id IS NULL;
    """)


def downgrade():
    op.drop_constraint('fk_usuarios_perfil_acesso', 'usuarios', type_='foreignkey')
    op.drop_index('ix_usuarios_perfil_id', table_name='usuarios')
    op.drop_index('ix_usuarios_cracha', table_name='usuarios')
    op.drop_column('usuarios', 'perfil_id')
    op.drop_column('usuarios', 'cracha')

    op.drop_index('ix_convites_acesso_status', table_name='convites_acesso')
    op.drop_index('ix_convites_acesso_perfil_id', table_name='convites_acesso')
    op.drop_index('ix_convites_acesso_email_destino', table_name='convites_acesso')
    op.drop_index('ix_convites_acesso_cracha', table_name='convites_acesso')
    op.drop_index('ix_convites_acesso_codigo_ativacao', table_name='convites_acesso')
    op.drop_table('convites_acesso')

    op.drop_index('ix_perfis_acesso_codigo', table_name='perfis_acesso')
    op.drop_table('perfis_acesso')