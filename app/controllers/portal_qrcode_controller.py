import re
from flask import Blueprint, jsonify, render_template, request, send_file
from app.services.qrcode_service import (
    buscar_retirada_por_codigo,
    consultar_retirada_por_cracha_e_cpf,
    gerar_qrcode_bytes,
)

portal_qrcode_bp = Blueprint('portal_qrcode', __name__)


@portal_qrcode_bp.route('/meu-qrcode', methods=['GET'])
def pagina_meu_qrcode():
    """Página pública para o colaborador consultar e baixar o próprio QR Code."""
    return render_template('portal_qrcode.html')


@portal_qrcode_bp.route('/api/publico/consultar-qrcode', methods=['POST'])
def consultar_qrcode_publico():
    """Valida crachá + CPF e retorna os dados públicos do kit (sem expor o CPF)."""
    data = request.get_json(silent=True) or {}
    cracha_raw = str(data.get('cracha', '')).strip()
    cpf_digitos = re.sub(r'\D', '', str(data.get('cpf', '')))

    if not cracha_raw or not cracha_raw.isdigit():
        return jsonify({
            'sucesso': False,
            'mensagem': 'Informe um número de crachá válido.'
        }), 400

    if len(cpf_digitos) != 11:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Informe um CPF válido com 11 dígitos.'
        }), 400

    dados = consultar_retirada_por_cracha_e_cpf(int(cracha_raw), cpf_digitos)
    if not dados:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Nenhum kit encontrado para o crachá e CPF informados.'
        }), 404

    return jsonify({'sucesso': True, 'dados': dados}), 200


@portal_qrcode_bp.route('/api/publico/qrcode-img/<string:codigo_retirada>', methods=['GET'])
def imagem_qrcode_publico(codigo_retirada):
    """Gera e devolve a imagem PNG do QR Code em memória para o código informado."""
    registro = buscar_retirada_por_codigo(codigo_retirada)
    if not registro:
        return jsonify({'sucesso': False, 'mensagem': 'Código de retirada não encontrado.'}), 404

    img_buffer = gerar_qrcode_bytes(codigo_retirada)
    download = request.args.get('download') == '1'

    return send_file(
        img_buffer,
        mimetype='image/png',
        as_attachment=download,
        download_name=f'qrcode_kit_{codigo_retirada[:8]}.png'
    )