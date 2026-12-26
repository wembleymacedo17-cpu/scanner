from flask import Blueprint, jsonify, render_template, request, session

from app.models import PerfilAcesso, Usuario, db
from app.services.acesso_service import (
    CATALOGO_PERMISSOES,
    EMAIL_MASTER,
    ativar_convite,
    atualizar_perfil,
    criar_convite,
    criar_perfil,
    derivar_perfil_legado,
    excluir_perfil,
    listar_convites,
    listar_perfis,
    reenviar_convite,
    remover_convite,
    requer_permissao,
    validar_colaborador_para_convite,
)

acessos_bp = Blueprint('acessos', __name__)


def _link_base_requisicao() -> str:
    return request.host_url.rstrip('/')


@acessos_bp.route('/ativar-convite', methods=['GET'])
def pagina_ativar_convite():
    codigo = request.args.get('codigo', '').strip().upper()
    return render_template('ativar_convite.html', codigo_inicial=codigo)


@acessos_bp.route('/api/publico/ativar-convite', methods=['POST'])
def api_ativar_convite():
    data = request.get_json(silent=True) or {}
    ok, msg, usuario = ativar_convite(
        codigo_raw=data.get('codigo_ativacao', ''),
        senha=data.get('senha', ''),
        confirma_senha=data.get('confirma_senha', ''),
    )
    status_http = 200 if ok else 400
    return jsonify({'sucesso': ok, 'mensagem': msg, 'usuario': usuario}), status_http


@acessos_bp.route('/api/perfis-acesso', methods=['GET'])
@requer_permissao('acessos.gerenciar', api=True)
def api_listar_perfis():
    return jsonify({
        'sucesso': True,
        'perfis': listar_perfis(),
        'catalogo_permissoes': CATALOGO_PERMISSOES,
    }), 200


@acessos_bp.route('/api/perfis-acesso', methods=['POST'])
@requer_permissao('acessos.gerenciar', api=True)
def api_criar_perfil():
    data = request.get_json(silent=True) or {}
    ok, msg, perfil = criar_perfil(
        nome=data.get('nome', ''),
        descricao=data.get('descricao', ''),
        permissoes=data.get('permissoes', []),
    )
    return jsonify({'sucesso': ok, 'mensagem': msg, 'perfil': perfil}), (201 if ok else 400)


@acessos_bp.route('/api/perfis-acesso/<int:perfil_id>', methods=['PUT'])
@requer_permissao('acessos.gerenciar', api=True)
def api_atualizar_perfil(perfil_id):
    data = request.get_json(silent=True) or {}
    ok, msg, perfil = atualizar_perfil(
        perfil_id=perfil_id,
        nome=data.get('nome'),
        descricao=data.get('descricao'),
        permissoes=data.get('permissoes', []),
    )
    return jsonify({'sucesso': ok, 'mensagem': msg, 'perfil': perfil}), (200 if ok else 400)


@acessos_bp.route('/api/perfis-acesso/<int:perfil_id>', methods=['DELETE'])
@requer_permissao('acessos.gerenciar', api=True)
def api_excluir_perfil(perfil_id):
    ok, msg = excluir_perfil(perfil_id)
    return jsonify({'sucesso': ok, 'mensagem': msg}), (200 if ok else 400)


@acessos_bp.route('/api/convites/validar-colaborador/<string:cracha>', methods=['GET'])
@requer_permissao('acessos.gerenciar', api=True)
def api_validar_colaborador_convite(cracha):
    ok, msg, info = validar_colaborador_para_convite(cracha)
    payload = {'sucesso': ok, 'mensagem': msg}
    if ok:
        payload['colaborador'] = info
        return jsonify(payload), 200
    if isinstance(info, dict):
        payload.update(info)
    return jsonify(payload), 400


@acessos_bp.route('/api/convites', methods=['GET'])
@requer_permissao('acessos.gerenciar', api=True)
def api_listar_convites():
    return jsonify({'sucesso': True, 'convites': listar_convites()}), 200


@acessos_bp.route('/api/convites', methods=['POST'])
@requer_permissao('acessos.gerenciar', api=True)
def api_criar_convite():
    data = request.get_json(silent=True) or {}
    ok, msg, info = criar_convite(
        cracha_raw=data.get('cracha'),
        email_destino=data.get('email_destino', ''),
        perfil_id=data.get('perfil_id'),
        dias_validade=data.get('dias_validade', 7),
        criado_por_id=session.get('usuario_id'),
        link_base=_link_base_requisicao(),
    )
    if not ok:
        payload = {'sucesso': False, 'mensagem': msg}
        if isinstance(info, dict):
            payload.update(info)
        return jsonify(payload), 400
    payload = {'sucesso': True, 'mensagem': msg}
    payload.update(info or {})
    return jsonify(payload), 201


@acessos_bp.route('/api/convites/<int:convite_id>/reenviar', methods=['POST'])
@requer_permissao('acessos.gerenciar', api=True)
def api_reenviar_convite(convite_id):
    ok, msg = reenviar_convite(convite_id, _link_base_requisicao())
    return jsonify({'sucesso': ok, 'mensagem': msg}), (200 if ok else 400)


@acessos_bp.route('/api/convites/<int:convite_id>', methods=['DELETE'])
@requer_permissao('acessos.gerenciar', api=True)
def api_remover_convite(convite_id):
    ok, msg = remover_convite(convite_id)
    return jsonify({'sucesso': ok, 'mensagem': msg}), (200 if ok else 400)


@acessos_bp.route('/api/acessos/usuarios', methods=['GET'])
@requer_permissao('acessos.gerenciar', api=True)
def api_listar_usuarios_acesso():
    usuarios = Usuario.query.order_by(Usuario.data_criacao.desc()).all()
    lista = []
    for u in usuarios:
        pa = u.perfil_acesso
        is_super = bool((pa and pa.is_superadmin) or (u.email or '').strip().lower() == EMAIL_MASTER)
        lista.append({
            'id_usuario': u.id_usuario,
            'cracha': u.cracha,
            'nome': u.nome,
            'email': u.email,
            'perfil': u.perfil,
            'perfil_id': u.perfil_id,
            'perfil_nome': pa.nome if pa else u.perfil,
            'is_superadmin': is_super,
            'ativo': bool(u.ativo),
        })
    return jsonify({
        'sucesso': True,
        'usuario_logado_id': session.get('usuario_id'),
        'usuarios': lista,
    }), 200


@acessos_bp.route('/api/acessos/usuarios/<int:id_usuario>/perfil', methods=['PUT'])
@requer_permissao('acessos.gerenciar', api=True)
def api_alterar_perfil_usuario(id_usuario):
    if session.get('usuario_id') == id_usuario:
        return jsonify({'sucesso': False, 'mensagem': 'Você não pode alterar o próprio perfil.'}), 400

    user = db.session.get(Usuario, id_usuario)
    if not user:
        return jsonify({'sucesso': False, 'mensagem': 'Usuário não encontrado.'}), 404
    if (user.email or '').strip().lower() == EMAIL_MASTER:
        return jsonify({'sucesso': False, 'mensagem': 'O usuário Administrador Master é protegido.'}), 400

    data = request.get_json(silent=True) or {}
    perfil_id = data.get('perfil_id')
    perfil = db.session.get(PerfilAcesso, int(perfil_id or 0))
    if not perfil or not perfil.ativo:
        return jsonify({'sucesso': False, 'mensagem': 'Selecione um perfil válido.'}), 400

    user.perfil_id = perfil.id
    user.perfil = derivar_perfil_legado(perfil)
    db.session.commit()
    return jsonify({'sucesso': True, 'mensagem': f'Perfil alterado para "{perfil.nome}".'}), 200


@acessos_bp.route('/api/acessos/usuarios/<int:id_usuario>/senha', methods=['PUT'])
@requer_permissao('acessos.gerenciar', api=True)
def api_alterar_senha_usuario(id_usuario):
    user = db.session.get(Usuario, id_usuario)
    if not user:
        return jsonify({'sucesso': False, 'mensagem': 'Usuário não encontrado.'}), 404
    if (user.email or '').strip().lower() == EMAIL_MASTER and session.get('usuario_id') != id_usuario:
        return jsonify({'sucesso': False, 'mensagem': 'A senha do Master só pode ser alterada por ele mesmo.'}), 403

    data = request.get_json(silent=True) or {}
    nova_senha = (data.get('nova_senha') or '').strip()
    if len(nova_senha) < 6:
        return jsonify({'sucesso': False, 'mensagem': 'A nova senha deve ter pelo menos 6 caracteres.'}), 400

    user.set_senha(nova_senha)
    db.session.commit()
    return jsonify({'sucesso': True, 'mensagem': 'Senha atualizada com sucesso!'}), 200


@acessos_bp.route('/api/acessos/usuarios/<int:id_usuario>/alternar-status', methods=['PUT'])
@requer_permissao('acessos.gerenciar', api=True)
def api_alternar_status_usuario(id_usuario):
    if session.get('usuario_id') == id_usuario:
        return jsonify({'sucesso': False, 'mensagem': 'Você não pode bloquear a própria conta.'}), 400

    user = db.session.get(Usuario, id_usuario)
    if not user:
        return jsonify({'sucesso': False, 'mensagem': 'Usuário não encontrado.'}), 404
    if (user.email or '').strip().lower() == EMAIL_MASTER:
        return jsonify({'sucesso': False, 'mensagem': 'O usuário Administrador Master não pode ser bloqueado.'}), 400

    user.ativo = not bool(user.ativo)
    if not user.ativo:
        user.session_token = None
    db.session.commit()

    acao = 'ativado' if user.ativo else 'bloqueado'
    return jsonify({'sucesso': True, 'mensagem': f'Acesso de "{user.nome}" {acao} com sucesso!'}), 200