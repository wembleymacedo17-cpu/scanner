from datetime import timedelta

from flask import Blueprint, jsonify, request, session

from app.services.acesso_service import requer_permissao
from app.services.reciclagem_service import (
    auditar_desligados_edital,
    executar_reciclagem_lote,
    listar_itens_lote,
    listar_lotes_reciclagem,
    reverter_item_reciclagem,
    reverter_lote_reciclagem,
)

reciclagem_bp = Blueprint('reciclagem', __name__)


def _usuario_atual() -> str:
    return session.get('usuario_nome') or session.get('usuario_email') or 'admin'


@reciclagem_bp.route('/api/reciclagem/auditar', methods=['GET'])
@requer_permissao('config.editais', api=True)
def get_auditar_desligados():
    id_edital = request.args.get('id_edital', type=int)
    resultado = auditar_desligados_edital(id_edital=id_edital)
    return jsonify({'sucesso': True, **resultado}), 200


@reciclagem_bp.route('/api/reciclagem/executar', methods=['POST'])
@requer_permissao('config.editais', api=True)
def post_executar_reciclagem():
    dados = request.get_json(silent=True) or {}
    selecionados = dados.get('selecionados') or []
    id_edital = dados.get('id_edital')
    observacao = (dados.get('observacao') or '').strip()

    try:
        ok, msg, resumo, status_http = executar_reciclagem_lote(
            selecionados=selecionados,
            executado_por=_usuario_atual(),
            id_edital=id_edital,
            observacao=observacao,
        )
        return jsonify({'sucesso': ok, 'mensagem': msg, 'resumo': resumo}), status_http
    except ValueError as exc:
        return jsonify({'sucesso': False, 'mensagem': str(exc)}), 400
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao executar reciclagem: {exc}'}), 500


@reciclagem_bp.route('/api/reciclagem/lotes', methods=['GET'])
@requer_permissao('config.editais', api=True)
def get_lotes_reciclagem():
    lotes = listar_lotes_reciclagem()
    return jsonify({'sucesso': True, 'lotes': lotes}), 200


@reciclagem_bp.route('/api/reciclagem/lotes/<int:id_lote>/itens', methods=['GET'])
@requer_permissao('config.editais', api=True)
def get_itens_lote_reciclagem(id_lote):
    itens = listar_itens_lote(id_lote)
    return jsonify({'sucesso': True, 'itens': itens}), 200


@reciclagem_bp.route('/api/reciclagem/itens/<int:id_item>/reverter', methods=['POST'])
@requer_permissao('config.editais', api=True)
def post_reverter_item_reciclagem(id_item):
    dados = request.get_json(silent=True) or {}
    motivo = (dados.get('motivo') or '').strip()
    modelo_substituto = (dados.get('modelo_substituto') or '').strip() or None

    try:
        _, payload, status_http = reverter_item_reciclagem(
            id_item=id_item,
            revertido_por=_usuario_atual(),
            motivo_reversao=motivo,
            modelo_substituto=modelo_substituto,
        )
        return jsonify(payload), status_http
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao reverter item: {exc}'}), 500


@reciclagem_bp.route('/api/reciclagem/lotes/<int:id_lote>/reverter', methods=['POST'])
@requer_permissao('config.editais', api=True)
def post_reverter_lote_reciclagem(id_lote):
    dados = request.get_json(silent=True) or {}
    motivo = (dados.get('motivo') or '').strip()

    try:
        _, payload, status_http = reverter_lote_reciclagem(
            id_lote=id_lote,
            revertido_por=_usuario_atual(),
            motivo_reversao=motivo,
        )
        return jsonify(payload), status_http
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao reverter lote: {exc}'}), 500