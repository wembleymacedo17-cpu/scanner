from flask import Blueprint, jsonify, request, session

from app.services.acesso_service import requer_permissao
from app.services.sanitizacao_service import (
    aplicar_sanitizacoes,
    auditar_sanitizacao_retiradas,
    listar_historico_sanitizacao,
    reverter_sanitizacao,
    reverter_todas_sanitizacoes,
)


sanitizacao_bp = Blueprint('sanitizacao', __name__)


def _usuario_atual() -> str:
    return session.get('usuario_nome') or session.get('usuario_email') or 'admin'


@sanitizacao_bp.route('/api/sanitizacao/auditar', methods=['GET'])
@requer_permissao('config.editais', api=True)
def get_auditar_sanitizacao():
    usar_ia = request.args.get('usar_ia', 'false').lower() in ('1', 'true', 'sim')
    limite_ia = min(30, max(1, request.args.get('limite_ia', default=15, type=int)))
    resultado = auditar_sanitizacao_retiradas(usar_ia_fuzzy=usar_ia, limite_ia=limite_ia)
    return jsonify({'sucesso': True, **resultado}), 200


@sanitizacao_bp.route('/api/sanitizacao/aplicar', methods=['POST'])
@requer_permissao('config.editais', api=True)
def post_aplicar_sanitizacao():
    dados = request.get_json(silent=True) or {}
    correcoes = dados.get('correcoes') or []
    try:
        ok, msg, resumo, status_http = aplicar_sanitizacoes(
            correcoes=correcoes,
            aplicado_por=_usuario_atual(),
        )
        return jsonify({'sucesso': ok, 'mensagem': msg, 'resumo': resumo}), status_http
    except ValueError as exc:
        return jsonify({'sucesso': False, 'mensagem': str(exc)}), 400
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao aplicar sanitização: {exc}'}), 500


@sanitizacao_bp.route('/api/sanitizacao/historico', methods=['GET'])
@requer_permissao('config.editais', api=True)
def get_historico_sanitizacao():
    itens = listar_historico_sanitizacao()
    return jsonify({'sucesso': True, 'historico': itens}), 200


@sanitizacao_bp.route('/api/sanitizacao/<int:id_auditoria>/reverter', methods=['POST'])
@requer_permissao('config.editais', api=True)
def post_reverter_sanitizacao(id_auditoria):
    dados = request.get_json(silent=True) or {}
    motivo = (dados.get('motivo') or '').strip()
    try:
        _, payload, status_http = reverter_sanitizacao(
            id_auditoria=id_auditoria,
            revertido_por=_usuario_atual(),
            motivo_reversao=motivo,
        )
        return jsonify(payload), status_http
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao reverter sanitização: {exc}'}), 500


@sanitizacao_bp.route('/api/sanitizacao/reverter-todos', methods=['POST'])
@requer_permissao('config.editais', api=True)
def post_reverter_todas_sanitizacoes():
    dados = request.get_json(silent=True) or {}
    motivo = (dados.get('motivo') or '').strip()
    try:
        _, payload, status_http = reverter_todas_sanitizacoes(
            revertido_por=_usuario_atual(),
            motivo_reversao=motivo,
        )
        return jsonify(payload), status_http
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao reverter sanitizações em lote: {exc}'}), 500    