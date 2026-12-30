from datetime import datetime, timedelta, timezone
from functools import wraps
import re
import secrets

from flask import jsonify, redirect, session, url_for
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.models import (
    Colaborador,
    ConviteAcesso,
    PerfilAcesso,
    Usuario,
    db,
)
from app.services.email_service import enviar_email_detalhado

EMAIL_MASTER = 'admin@funfarme.com.br'

ALFABETO_HASH = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'

CATALOGO_PERMISSOES = [
    {
        'grupo': 'Operação de Balcão',
        'itens': [
            {
                'codigo': 'entrega.buscar',
                'nome': 'Buscar (Manual)',
                'descricao': 'Acesso à tela de busca manual para entrega de kits.',
            },
            {
                'codigo': 'entrega.qrcode',
                'nome': 'Leitor QR Code',
                'descricao': 'Acesso à leitura por câmera para baixa rápida de kits.',
            },
            {
                'codigo': 'historico.proprio',
                'nome': 'Histórico Próprio',
                'descricao': 'Visualizar apenas as próprias baixas realizadas.',
            },
            {
                'codigo': 'historico.gerenciar',
                'nome': 'Gerenciar Histórico',
                'descricao': 'Ver ranking de operadores, editar e revogar baixas.',
            },
        ],
    },
    {
        'grupo': 'Gestão e Auditoria',
        'itens': [
            {
                'codigo': 'dashboard.ver',
                'nome': 'Dashboard',
                'descricao': 'Acesso aos indicadores gerenciais e gráficos.',
            },
            {
                'codigo': 'estoque.ver',
                'nome': 'Visualizar Estoque',
                'descricao': 'Consultar saldos, reservas, sobras e extratos.',
            },
            {
                'codigo': 'estoque.gerenciar',
                'nome': 'Gerenciar Estoque',
                'descricao': 'Dar entrada manual/Excel, ajustar saldo e bloquear bolsas.',
            },
            {
                'codigo': 'revisao_rh.acessar',
                'nome': 'Revisão RH',
                'descricao': 'Acessar fila de quarentena para aprovar ou reprovar inscrições.',
            },
        ],
    },
    {
        'grupo': 'Administração',
        'itens': [
            {
                'codigo': 'acessos.gerenciar',
                'nome': 'Gestão de Acessos',
                'descricao': 'Gerenciar usuários, perfis personalizados e convites por hash.',
            },
            {
                'codigo': 'config.editais',
                'nome': 'Config. Global — Editais & Regras',
                'descricao': 'Gerenciar editais ativos, chaves da campanha e exportação de pré-compra.',
            },
            {
                'codigo': 'config.bolsas',
                'nome': 'Config. Global — Catálogo e Bolsas',
                'descricao': 'Gerenciar modelos de bolsas por escolaridade e fotos no Amazon S3.',
            },
         {
                'codigo': 'config.ia_modelos',
                'nome': 'Config. Global — Modelos de IA',
                'descricao': 'Gerenciar ordem de fallback dos modelos Gemini, telemetria e testes ao vivo.',
            },
            {
                'codigo': 'config.reciclagem',
                'nome': 'Config. Global — Reciclagem de Desligados',
                'descricao': 'Auditar ex-colaboradores desligados e liberar bolsas reservadas.',
            },
        ],
    },
]

CODIGOS_PERMISSOES_VALIDOS = {
    item['codigo']
    for grupo in CATALOGO_PERMISSOES
    for item in grupo['itens']
}

PERMISSOES_ADMIN_LEGADO = {
    'historico.gerenciar',
    'dashboard.ver',
    'estoque.ver',
    'estoque.gerenciar',
    'revisao_rh.acessar',
    'acessos.gerenciar',
    'config.editais',
    'config.bolsas',
    'config.ia_modelos',
    'config.reciclagem',
}


def _agora_utc_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _normalizar_cracha(cracha_raw) -> int | None:
    digitos = re.sub(r'\D', '', str(cracha_raw or ''))
    if not digitos:
        return None
    try:
        valor = int(digitos)
        return valor if valor > 0 else None
    except ValueError:
        return None


def _gerar_codigo_perfil(nome: str) -> str:
    base = re.sub(r'[^A-Z0-9]+', '_', nome.strip().upper()).strip('_')
    base = (base or 'PERFIL')[:26]
    sufixo = ''.join(secrets.choice(ALFABETO_HASH) for _ in range(4))
    return f'CUSTOM_{base}_{sufixo}'[:40]


def gerar_hash_convite(tamanho: int = 8) -> str:
    for _ in range(50):
        codigo = ''.join(secrets.choice(ALFABETO_HASH) for _ in range(tamanho))
        existe = ConviteAcesso.query.filter_by(codigo_ativacao=codigo).first()
        if not existe:
            return codigo
    raise RuntimeError('Não foi possível gerar um código de ativação único.')


def derivar_perfil_legado(perfil_acesso: PerfilAcesso | None) -> str:
    if not perfil_acesso:
        return 'OPERADOR'
    if perfil_acesso.is_superadmin or perfil_acesso.codigo == 'ADMIN':
        return 'ADMIN'
    perms = set(perfil_acesso.permissoes or [])
    if perms.intersection(PERMISSOES_ADMIN_LEGADO):
        return 'ADMIN'
    return 'OPERADOR'


PERMISSOES_CONFIG_GLOBAL = {
    'config.editais',
    'config.bolsas',
    'config.ia_modelos',
    'config.reciclagem',
    'config.global',
}


def tem_alguma_permissao(*codigos: str) -> bool:
    return any(tem_permissao(cod) for cod in codigos)


def carregar_dados_sessao_perfil(user: Usuario) -> dict:
    pa = user.perfil_acesso
    if not pa and user.perfil_id:
        pa = db.session.get(PerfilAcesso, user.perfil_id)

    if pa:
        is_super = bool(pa.is_superadmin or (user.email or '').strip().lower() == EMAIL_MASTER)
        brutas = sorted(CODIGOS_PERMISSOES_VALIDOS) if is_super else list(pa.permissoes or [])
        if 'config.global' in brutas:
            brutas.extend(['config.editais', 'config.bolsas', 'config.ia_modelos', 'config.reciclagem'])
        permissoes = sorted({p for p in brutas if p in CODIGOS_PERMISSOES_VALIDOS})
        return {
            'usuario_perfil_id': pa.id,
            'usuario_perfil_nome': pa.nome,
            'usuario_permissoes': permissoes,
            'usuario_is_superadmin': is_super,
            'usuario_perfil': derivar_perfil_legado(pa),
        }

    perfil_legado = (user.perfil or 'OPERADOR').strip().upper()
    is_super = (user.email or '').strip().lower() == EMAIL_MASTER
    if is_super or perfil_legado == 'ADMIN':
        permissoes = sorted(CODIGOS_PERMISSOES_VALIDOS)
    else:
        permissoes = ['entrega.buscar', 'entrega.qrcode', 'historico.proprio']

    return {
        'usuario_perfil_id': None,
        'usuario_perfil_nome': 'Superadmin (Master)' if is_super else perfil_legado,
        'usuario_permissoes': permissoes,
        'usuario_is_superadmin': is_super,
        'usuario_perfil': 'ADMIN' if (is_super or perfil_legado == 'ADMIN') else 'OPERADOR',
    }

def tem_permissao(codigo_perm: str) -> bool:
    user_id = session.get('usuario_id')
    if not user_id:
        return False
    if session.get('usuario_is_superadmin'):
        return True
    perms = session.get('usuario_permissoes')
    if isinstance(perms, list):
        return codigo_perm in perms
    if session.get('usuario_perfil') == 'ADMIN':
        return True
    return codigo_perm in ('entrega.buscar', 'entrega.qrcode', 'historico.proprio')


def requer_permissao(codigo_perm: str, api: bool = False):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get('usuario_id'):
                if api:
                    return jsonify({'sucesso': False, 'mensagem': 'Usuário não autenticado.'}), 401
                return redirect(url_for('login_page'))
            if not tem_permissao(codigo_perm):
                if api:
                    return jsonify({'sucesso': False, 'mensagem': 'Acesso negado para o seu perfil.'}), 403
                return redirect(url_for('index'))
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def listar_perfis() -> list[dict]:
    contagem_rows = (
        db.session.query(Usuario.perfil_id, func.count(Usuario.id_usuario))
        .group_by(Usuario.perfil_id)
        .all()
    )
    mapa_qtd = {pid: qtd for pid, qtd in contagem_rows if pid is not None}

    perfis = (
        PerfilAcesso.query
        .filter_by(ativo=True)
        .order_by(PerfilAcesso.is_superadmin.desc(), PerfilAcesso.is_sistema.desc(), PerfilAcesso.nome.asc())
        .all()
    )
    return [p.to_dict(qtd_usuarios=mapa_qtd.get(p.id, 0)) for p in perfis]


def criar_perfil(nome: str, descricao: str, permissoes: list) -> tuple[bool, str, dict | None]:
    nome_limpo = (nome or '').strip()
    if len(nome_limpo) < 3:
        return False, 'O nome do perfil deve ter pelo menos 3 caracteres.', None

    perms_limpas = sorted({p for p in (permissoes or []) if p in CODIGOS_PERMISSOES_VALIDOS})
    if not perms_limpas:
        return False, 'Selecione pelo menos uma permissão para o perfil.', None

    existente = PerfilAcesso.query.filter(func.lower(PerfilAcesso.nome) == nome_limpo.lower()).first()
    if existente:
        return False, f'Já existe um perfil com o nome "{nome_limpo}".', None

    perfil = PerfilAcesso(
        codigo=_gerar_codigo_perfil(nome_limpo),
        nome=nome_limpo,
        descricao=(descricao or '').strip()[:255] or None,
        permissoes=perms_limpas,
        is_superadmin=False,
        is_sistema=False,
        ativo=True,
    )
    db.session.add(perfil)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False, 'Não foi possível criar o perfil por conflito de código.', None
    return True, f'Perfil "{perfil.nome}" criado com sucesso!', perfil.to_dict(qtd_usuarios=0)


def atualizar_perfil(perfil_id: int, nome: str | None, descricao: str | None, permissoes: list) -> tuple[bool, str, dict | None]:
    perfil = db.session.get(PerfilAcesso, perfil_id)
    if not perfil:
        return False, 'Perfil não encontrado.', None
    if perfil.is_superadmin:
        return False, 'O perfil Superadmin é protegido e não pode ser alterado.', None

    perms_limpas = sorted({p for p in (permissoes or []) if p in CODIGOS_PERMISSOES_VALIDOS})
    if not perms_limpas:
        return False, 'Selecione pelo menos uma permissão para o perfil.', None

    if not perfil.is_sistema and nome is not None:
        nome_limpo = nome.strip()
        if len(nome_limpo) < 3:
            return False, 'O nome do perfil deve ter pelo menos 3 caracteres.', None
        duplicado = (
            PerfilAcesso.query
            .filter(func.lower(PerfilAcesso.nome) == nome_limpo.lower(), PerfilAcesso.id != perfil.id)
            .first()
        )
        if duplicado:
            return False, f'Já existe outro perfil com o nome "{nome_limpo}".', None
        perfil.nome = nome_limpo

    if descricao is not None:
        perfil.descricao = descricao.strip()[:255] or None

    perfil.permissoes = perms_limpas

    perfil_legado_novo = derivar_perfil_legado(perfil)
    Usuario.query.filter_by(perfil_id=perfil.id).update(
        {'perfil': perfil_legado_novo},
        synchronize_session=False,
    )

    db.session.commit()
    qtd = Usuario.query.filter_by(perfil_id=perfil.id).count()
    return True, f'Perfil "{perfil.nome}" atualizado com sucesso!', perfil.to_dict(qtd_usuarios=qtd)


def excluir_perfil(perfil_id: int) -> tuple[bool, str]:
    perfil = db.session.get(PerfilAcesso, perfil_id)
    if not perfil:
        return False, 'Perfil não encontrado.'
    if perfil.is_superadmin or perfil.is_sistema:
        return False, 'Perfis padrão do sistema não podem ser excluídos.'

    qtd_usuarios = Usuario.query.filter_by(perfil_id=perfil.id).count()
    if qtd_usuarios > 0:
        return False, f'Não é possível excluir: {qtd_usuarios} usuário(s) ainda estão vinculados a este perfil.'

    qtd_convites = ConviteAcesso.query.filter_by(perfil_id=perfil.id, status='DISPONIVEL').count()
    if qtd_convites > 0:
        return False, f'Não é possível excluir: existem {qtd_convites} convite(s) ativos usando este perfil.'

    db.session.delete(perfil)
    db.session.commit()
    return True, f'Perfil "{perfil.nome}" excluído com sucesso!'


def _expirar_convites_vencidos() -> None:
    agora = _agora_utc_naive()
    atualizados = (
        ConviteAcesso.query.filter(
            ConviteAcesso.status == 'DISPONIVEL',
            ConviteAcesso.expira_em < agora,
        ).update({'status': 'EXPIRADO'}, synchronize_session=False)
    )
    if atualizados:
        db.session.commit()


def validar_colaborador_para_convite(cracha_raw) -> tuple[bool, str, dict | None]:
    cracha = _normalizar_cracha(cracha_raw)
    if not cracha:
        return False, 'Informe um número de crachá válido.', None

    colab = db.session.get(Colaborador, cracha)
    if not colab:
        return False, f'Crachá {cracha} não encontrado na base de colaboradores.', None

    _expirar_convites_vencidos()

    convite_ativo = ConviteAcesso.query.filter_by(cracha=cracha, status='DISPONIVEL').first()
    if convite_ativo:
        return (
            False,
            f'Já existe uma hash disponível ({convite_ativo.codigo_ativacao}) para o crachá {cracha}.',
            {'convite_duplicado': True, 'cracha': cracha},
        )

    usuario_existente = Usuario.query.filter_by(cracha=cracha).first()
    if usuario_existente:
        return (
            False,
            f'O crachá {cracha} já possui usuário cadastrado ({usuario_existente.email}).',
            {'usuario_existente': True, 'cracha': cracha},
        )

    return True, 'Colaborador validado.', {
        'cracha': colab.cracha,
        'nome': colab.nome,
        'titulo_reduzido_cargo': colab.titulo_reduzido_cargo or '',
        'titulo_centro_custo': colab.titulo_centro_custo or '',
        'nome_filial': colab.nome_filial or '',
    }


def enviar_email_convite(
    email_destino: str,
    nome_convidado: str,
    perfil_nome: str,
    codigo_ativacao: str,
    expira_em: datetime,
    link_ativacao: str,
) -> tuple[bool, str]:
    expira_utc = expira_em.astimezone(timezone.utc) if expira_em.tzinfo else expira_em
    expira_str = expira_utc.strftime('%d/%m/%Y às %H:%M')
    assunto = 'Convite de Acesso — Sistema Kits Escolares Funfarme'

    texto = (
        f'Olá, {nome_convidado}!\n\n'
        f'Você recebeu um convite para acessar o sistema Kits Escolares Funfarme com o perfil: {perfil_nome}.\n\n'
        f'Seu código de ativação (hash): {codigo_ativacao}\n'
        f'Validade: {expira_str} (UTC)\n\n'
        f'Para ativar sua conta e definir sua senha, acesse:\n{link_ativacao}\n'
    )

    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background:#f8fafc; padding:24px; color:#0f172a;">
        <div style="max-width:520px; margin:0 auto; background:#ffffff; border:1px solid #e2e8f0; border-radius:14px; padding:28px;">
            <h2 style="margin:0 0 8px 0; color:#0f172a;">Convite de Acesso — Kits Escolares</h2>
            <p style="margin:0 0 16px 0; color:#475569; font-size:14px;">
                Olá, <strong>{nome_convidado}</strong>! Você foi convidado(a) para acessar o sistema com o perfil <strong>{perfil_nome}</strong>.
            </p>
            <div style="background:#f1f5f9; border:1px dashed #64748b; border-radius:10px; padding:14px; text-align:center; margin-bottom:18px;">
                <div style="font-size:11px; text-transform:uppercase; color:#64748b; font-weight:700; letter-spacing:1px;">Código de Ativação (Hash)</div>
                <div style="font-family:monospace; font-size:26px; font-weight:800; color:#0284c7; letter-spacing:4px; margin-top:4px;">{codigo_ativacao}</div>
            </div>
            <p style="margin:0 0 18px 0; font-size:13px; color:#64748b;">
                Válido até <strong>{expira_str} (UTC)</strong>.
            </p>
            <a href="{link_ativacao}" style="display:inline-block; background:#0284c7; color:#ffffff; text-decoration:none; font-weight:700; padding:12px 22px; border-radius:10px; font-size:14px;">
                Ativar Minha Conta
            </a>
        </div>
    </div>
    """

    return enviar_email_detalhado(
        destinatarios=email_destino,
        assunto=assunto,
        corpo=texto,
        html_body=html,
    )


def criar_convite(
    cracha_raw,
    email_destino: str,
    perfil_id: int,
    dias_validade: int,
    criado_por_id: int | None,
    link_base: str,
) -> tuple[bool, str, dict | None]:
    ok_colab, msg_colab, info_colab = validar_colaborador_para_convite(cracha_raw)
    if not ok_colab or not info_colab:
        return False, msg_colab, info_colab

    email = (email_destino or '').strip().lower()
    if not email or '@' not in email:
        return False, 'Informe um e-mail de destino válido.', None

    if Usuario.query.filter(func.lower(Usuario.email) == email).first():
        return False, 'Já existe um usuário cadastrado com este e-mail.', None

    convite_email = ConviteAcesso.query.filter(
        func.lower(ConviteAcesso.email_destino) == email,
        ConviteAcesso.status == 'DISPONIVEL',
    ).first()
    if convite_email:
        return False, f'Já existe uma hash disponível ({convite_email.codigo_ativacao}) para este e-mail.', {
            'convite_duplicado': True,
        }

    try:
        perfil_id_int = int(perfil_id or 0)
    except (TypeError, ValueError):
        return False, 'Selecione um perfil de acesso válido.', None

    perfil = db.session.get(PerfilAcesso, perfil_id_int)
    if not perfil or not perfil.ativo:
        return False, 'Selecione um perfil de acesso válido.', None

    try:
        dias = int(dias_validade or 7)
    except (TypeError, ValueError):
        dias = 7
    if dias not in (3, 7, 15):
        dias = 7

    codigo = gerar_hash_convite()
    expira_em = _agora_utc_naive() + timedelta(days=dias)

    convite = ConviteAcesso(
        codigo_ativacao=codigo,
        cracha=info_colab['cracha'],
        nome_convidado=info_colab['nome'],
        email_destino=email,
        perfil_id=perfil.id,
        status='DISPONIVEL',
        expira_em=expira_em,
        criado_por_id=criado_por_id,
    )
    db.session.add(convite)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False, 'Não foi possível gerar o convite por conflito de código.', None

    link_ativacao = f"{link_base.rstrip('/')}/ativar-convite?codigo={codigo}"
    email_enviado, erro_envio = enviar_email_convite(
        email_destino=email,
        nome_convidado=convite.nome_convidado,
        perfil_nome=perfil.nome,
        codigo_ativacao=codigo,
        expira_em=expira_em,
        link_ativacao=link_ativacao,
    )

    return True, 'Convite gerado com sucesso!', {
        'id': convite.id,
        'codigo_ativacao': codigo,
        'cracha': convite.cracha,
        'colaborador': convite.nome_convidado,
        'perfil_nome': perfil.nome,
        'email_destino': email,
        'email_enviado': email_enviado,
        'erro_envio': erro_envio,
        'expira_em': convite.expira_em.strftime('%d/%m/%Y %H:%M'),
    }


def listar_convites() -> list[dict]:
    _expirar_convites_vencidos()
    convites = ConviteAcesso.query.order_by(ConviteAcesso.criado_em.desc()).limit(200).all()
    return [c.to_dict() for c in convites]


def reenviar_convite(convite_id: int, link_base: str) -> tuple[bool, str]:
    _expirar_convites_vencidos()
    convite = db.session.get(ConviteAcesso, convite_id)
    if not convite:
        return False, 'Convite não encontrado.'
    if convite.status_efetivo() != 'DISPONIVEL':
        return False, f'Não é possível reenviar um convite com status {convite.status_efetivo()}.'

    link_ativacao = f"{link_base.rstrip('/')}/ativar-convite?codigo={convite.codigo_ativacao}"
    enviado, erro = enviar_email_convite(
        email_destino=convite.email_destino,
        nome_convidado=convite.nome_convidado,
        perfil_nome=convite.perfil.nome if convite.perfil else 'Acesso',
        codigo_ativacao=convite.codigo_ativacao,
        expira_em=convite.expira_em,
        link_ativacao=link_ativacao,
    )
    if not enviado:
        return False, f'Falha ao reenviar e-mail: {erro}'
    return True, f'Convite reenviado com sucesso para {convite.email_destino}!'


def remover_convite(convite_id: int) -> tuple[bool, str]:
    convite = db.session.get(ConviteAcesso, convite_id)
    if not convite:
        return False, 'Convite não encontrado.'
    if convite.status == 'UTILIZADO':
        return False, 'Convites já utilizados não podem ser removidos.'

    db.session.delete(convite)
    db.session.commit()
    return True, 'Hash removida com sucesso!'


def ativar_convite(codigo_raw: str, senha: str, confirma_senha: str) -> tuple[bool, str, dict | None]:
    codigo = (codigo_raw or '').strip().upper()
    if not codigo:
        return False, 'Informe o código de ativação (hash).', None

    if not senha or len(senha) < 6:
        return False, 'A senha deve ter pelo menos 6 caracteres.', None
    if senha != confirma_senha:
        return False, 'As senhas informadas não conferem.', None

    _expirar_convites_vencidos()
    convite = ConviteAcesso.query.filter_by(codigo_ativacao=codigo).with_for_update().first()
    if not convite:
        db.session.rollback()
        return False, 'Código de ativação inválido.', None

    status_atual = convite.status_efetivo()
    if status_atual == 'UTILIZADO':
        db.session.rollback()
        return False, 'Este convite já foi utilizado.', None
    if status_atual == 'EXPIRADO':
        convite.status = 'EXPIRADO'
        db.session.commit()
        return False, 'Este convite está expirado. Solicite um novo ao Administrador.', None

    email_normalizado = (convite.email_destino or '').strip().lower()
    if not email_normalizado:
        db.session.rollback()
        return False, 'Convite sem e-mail de destino válido.', None

    if Usuario.query.filter(func.lower(Usuario.email) == email_normalizado).first():
        db.session.rollback()
        return False, 'Já existe uma conta cadastrada com este e-mail.', None

    if Usuario.query.filter_by(cracha=convite.cracha).first():
        db.session.rollback()
        return False, f'Já existe uma conta cadastrada para o crachá {convite.cracha}.', None

    perfil = db.session.get(PerfilAcesso, convite.perfil_id)
    novo_usuario = Usuario(
        cracha=convite.cracha,
        nome=convite.nome_convidado,
        email=email_normalizado,
        perfil=derivar_perfil_legado(perfil),
        perfil_id=convite.perfil_id,
        ativo=True,
    )
    novo_usuario.set_senha(senha)

    convite.status = 'UTILIZADO'
    convite.utilizado_em = _agora_utc_naive()

    db.session.add(novo_usuario)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False, 'Não foi possível ativar a conta: e-mail ou convite já em uso.', None

    return True, 'Conta ativada com sucesso! Você já pode fazer login.', {
        'email': novo_usuario.email,
        'nome': novo_usuario.nome,
        'cracha': novo_usuario.cracha,
    }