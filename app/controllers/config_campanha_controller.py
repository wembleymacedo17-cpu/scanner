import csv
from collections import Counter
from io import StringIO

from flask import Blueprint, Response, jsonify, request, session

from app.models import InscricaoDependente, InscricaoJovemAprendiz
from app.services.campanha_config_service import (
    ativar_edital,
    atualizar_configuracao_campanha,
    criar_edital,
    listar_editais,
    obter_configuracao_campanha,
    obter_resumo_pre_virada,
)

config_campanha_bp = Blueprint('config_campanha', __name__)


def _usuario_eh_admin() -> bool:
    return session.get('usuario_perfil') == 'ADMIN'


def _nome_usuario_logado() -> str:
    return session.get('usuario_nome') or session.get('usuario_email') or 'admin'


@config_campanha_bp.route('/api/campanha/config', methods=['GET'])
def get_config_campanha():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    config = obter_configuracao_campanha()
    return jsonify({
        'sucesso': True,
        'config': config.to_dict(),
        'editais': listar_editais(),
        'resumo_virada': obter_resumo_pre_virada(),
    }), 200


@config_campanha_bp.route('/api/campanha/config', methods=['PUT'])
def put_config_campanha():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    dados = request.get_json(silent=True) or {}
    try:
        config = atualizar_configuracao_campanha(dados, usuario_nome=_nome_usuario_logado())
        return jsonify({
            'sucesso': True,
            'mensagem': 'Configurações da campanha atualizadas com sucesso.',
            'config': config.to_dict(),
            'resumo_virada': obter_resumo_pre_virada(),
        }), 200
    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao atualizar campanha: {e}'}), 400


@config_campanha_bp.route('/api/campanha/editais', methods=['GET'])
def get_editais():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    return jsonify({'sucesso': True, 'editais': listar_editais()}), 200


@config_campanha_bp.route('/api/campanha/editais', methods=['POST'])
def post_criar_edital():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    dados = request.get_json(silent=True) or {}
    codigo = dados.get('codigo', '')
    nome = dados.get('nome', '')
    ciclo_ano = dados.get('ciclo_ano')
    ano_escolar = dados.get('ano_escolar_referencia')
    descricao = dados.get('descricao', '')
    ativar = bool(dados.get('ativar_imediatamente', False))

    if not ciclo_ano:
        return jsonify({'sucesso': False, 'mensagem': 'Informe o ano do ciclo.'}), 400

    try:
        edital = criar_edital(
            codigo=codigo,
            nome=nome,
            ciclo_ano=int(ciclo_ano),
            ano_escolar_referencia=str(ano_escolar or (int(ciclo_ano) + 1)),
            descricao=descricao,
            ativar_imediatamente=ativar,
            criado_por=_nome_usuario_logado(),
        )
        config = obter_configuracao_campanha()
        return jsonify({
            'sucesso': True,
            'mensagem': f'Edital "{edital.codigo}" criado com sucesso.',
            'edital': edital.to_dict(),
            'config': config.to_dict(),
            'editais': listar_editais(),
        }), 201
    except ValueError as e:
        return jsonify({'sucesso': False, 'mensagem': str(e)}), 400
    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao criar edital: {e}'}), 500


@config_campanha_bp.route('/api/campanha/editais/<int:id_edital>/ativar', methods=['POST'])
def post_ativar_edital(id_edital):
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    try:
        config = ativar_edital(id_edital, usuario_nome=_nome_usuario_logado())
        return jsonify({
            'sucesso': True,
            'mensagem': f'Edital ativo alterado para "{config.campanha_atual}".',
            'config': config.to_dict(),
            'editais': listar_editais(),
            'resumo_virada': obter_resumo_pre_virada(),
        }), 200
    except ValueError as e:
        return jsonify({'sucesso': False, 'mensagem': str(e)}), 404
    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao ativar edital: {e}'}), 500


@config_campanha_bp.route('/api/campanha/exportar-precompra', methods=['GET'])
def exportar_precompra():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    config = obter_configuracao_campanha()
    id_edital = request.args.get('id_edital', type=int) or config.id_edital_ativo

    deps = InscricaoDependente.query.filter(
        InscricaoDependente.id_edital == id_edital,
        InscricaoDependente.status_validacao != 'REPROVADO_RH',
    ).all()
    jovens = InscricaoJovemAprendiz.query.filter(
        InscricaoJovemAprendiz.id_edital == id_edital,
        InscricaoJovemAprendiz.status_validacao != 'REPROVADO_RH',
    ).all()

    contagem = Counter()
    for d in deps:
        contagem[(d.escolaridade, d.modelo_kit_escolhido, 'Dependente')] += 1
    for j in jovens:
        contagem[(j.escolaridade, j.modelo_kit_escolhido, 'Jovem Aprendiz')] += 1

    output = StringIO()
    output.write('\ufeff')
    writer = csv.writer(output, delimiter=';')
    writer.writerow(['Escolaridade', 'Modelo da Bolsa', 'Publico', 'Quantidade'])

    for (esc, mod, pub), qtd in sorted(contagem.items()):
        writer.writerow([esc, mod, pub, qtd])

    nome_arquivo = f'precompra_{config.campanha_atual.lower()}.csv'
    return Response(
        output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename="{nome_arquivo}"'},
    )