from flask import Blueprint, jsonify, render_template, request, session

from app.controllers.config_campanha_controller import CATALOGO_PADRAO_KITS
from app.services.campanha_config_service import obter_configuracao_campanha
from app.services.inscricao_service import (
    autenticar_colaborador_triplo,
    listar_modelos_por_escolaridade,
    parse_data_nascimento,
    registrar_inscricao_dependentes,
    registrar_inscricao_jovem_aprendiz,
    verificar_duplicidade_dependente,
)
from app.services.s3_docs_service import (
    carregar_catalogo_edital,
    listar_urls_imagens_kits,
    upload_documento_privado,
    validar_arquivo_upload,
)

inscricao_bp = Blueprint('inscricao', __name__)


def _obter_ip_cliente() -> str:
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or ''


@inscricao_bp.route('/inscricao', methods=['GET'])
def pagina_inscricao():
    config = obter_configuracao_campanha()
    return render_template(
        'inscricao_remanescentes.html',
        inscricoes_abertas=config.inscricoes_abertas,
        mensagem_fechamento=config.mensagem_fechamento or 'As inscrições estão encerradas no momento.',
        campanha_atual=config.campanha_atual,
        ciclo_ano=config.ciclo_ano,
        ano_escolar_referencia=config.ano_escolar_referencia,
        controlar_estoque=config.controlar_estoque_inscricao,
    )


@inscricao_bp.route('/api/inscricao/status', methods=['GET'])
def status_campanha_publico():
    config = obter_configuracao_campanha()
    return jsonify({
        'sucesso': True,
        'inscricoes_abertas': config.inscricoes_abertas,
        'campanha_atual': config.campanha_atual,
        'ciclo_ano': config.ciclo_ano,
        'ano_escolar_referencia': config.ano_escolar_referencia,
        'controlar_estoque_inscricao': config.controlar_estoque_inscricao,
        'usar_ia_automatica': config.usar_ia_automatica,
        'mensagem_fechamento': config.mensagem_fechamento or 'As inscrições estão encerradas no momento.',
    }), 200


@inscricao_bp.route('/api/inscricao/autenticar', methods=['POST'])
def autenticar_colaborador():
    dados = request.get_json(silent=True) or {}
    sucesso, mensagem, payload = autenticar_colaborador_triplo(
        cracha_raw=dados.get('cracha'),
        cpf_raw=dados.get('cpf'),
        data_nasc_raw=dados.get('data_nascimento'),
        ip_origem=_obter_ip_cliente(),
    )

    if not sucesso:
        return jsonify({'sucesso': False, 'mensagem': mensagem}), 400

    session['inscricao_cracha'] = payload['cracha']
    session['inscricao_is_jovem'] = payload['is_jovem_aprendiz']

    return jsonify({
        'sucesso': True,
        'mensagem': mensagem,
        'colaborador': payload,
    }), 200


@inscricao_bp.route('/api/inscricao/modelos', methods=['GET'])
def get_modelos_disponiveis():
    escolaridade = request.args.get('escolaridade', '').strip()
    if not escolaridade:
        return jsonify({'sucesso': False, 'mensagem': 'Escolaridade não informada.'}), 400

    config = obter_configuracao_campanha()
    resultado = listar_modelos_por_escolaridade(escolaridade)
    urls_mapa = listar_urls_imagens_kits(config.campanha_atual)

    if not resultado['modo_estoque']:
        catalogo_edital = carregar_catalogo_edital(config.campanha_atual, CATALOGO_PADRAO_KITS)
        nomes = catalogo_edital.get(escolaridade, [])
        modelos = [
            {
                'codigo_kit': nome,
                'sobra_livre': None,
                'url_imagem': urls_mapa.get(nome.replace(' ', '')),
            }
            for nome in nomes
        ]
    else:
        modelos = [
            {
                **m,
                'url_imagem': urls_mapa.get(m['codigo_kit'].replace(' ', '')),
            }
            for m in resultado['modelos']
        ]

    return jsonify({
        'sucesso': True,
        'escolaridade': escolaridade,
        'modo_estoque': resultado['modo_estoque'],
        'modelos': modelos,
    }), 200


@inscricao_bp.route('/api/inscricao/verificar-duplicidade', methods=['POST'])
def verificar_duplicidade():
    config = obter_configuracao_campanha()
    dados = request.get_json(silent=True) or {}
    nome_filho = (dados.get('nome_filho') or '').strip()
    data_nasc = parse_data_nascimento(dados.get('data_nascimento'))

    if not nome_filho or data_nasc is None:
        return jsonify({'sucesso': False, 'mensagem': 'Informe nome completo e data de nascimento.'}), 400

    duplicado = verificar_duplicidade_dependente(nome_filho, data_nasc, config.ciclo_ano)
    return jsonify({
        'sucesso': True,
        'duplicado': duplicado,
        'mensagem': (
            f'Este dependente já possui inscrição ativa no ciclo {config.ciclo_ano}.'
            if duplicado else 'Dependente liberado para inscrição.'
        ),
    }), 200


@inscricao_bp.route('/api/inscricao/upload-documento', methods=['POST'])
def upload_documento():
    cracha = session.get('inscricao_cracha')
    if not cracha:
        return jsonify({'sucesso': False, 'mensagem': 'Sessão expirada. Faça a identificação novamente.'}), 401

    if 'arquivo' not in request.files:
        return jsonify({'sucesso': False, 'mensagem': 'Nenhum arquivo enviado.'}), 400

    arquivo = request.files['arquivo']
    tipo_doc = (request.form.get('tipo_doc') or 'documento').strip().lower()

    valido, erro = validar_arquivo_upload(arquivo)
    if not valido:
        return jsonify({'sucesso': False, 'mensagem': erro}), 400

    config = obter_configuracao_campanha()
    conteudo = arquivo.read()
    chave_s3 = upload_documento_privado(
        file_bytes=conteudo,
        nome_original=arquivo.filename,
        mime_type=arquivo.mimetype,
        tipo_doc=tipo_doc,
        cracha=int(cracha),
        codigo_edital=config.campanha_atual,
    )

    if not chave_s3:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Não foi possível enviar o documento ao armazenamento. Verifique as variáveis S3 ou tente novamente.',
        }), 500

    return jsonify({
        'sucesso': True,
        'chave_s3': chave_s3,
        'tipo_doc': tipo_doc,
        'nome_arquivo': arquivo.filename,
    }), 200


@inscricao_bp.route('/api/inscricao/finalizar', methods=['POST'])
def finalizar_inscricao():
    cracha = session.get('inscricao_cracha')
    is_jovem = bool(session.get('inscricao_is_jovem', False))

    if not cracha:
        return jsonify({'sucesso': False, 'mensagem': 'Sessão expirada. Faça a identificação novamente.'}), 401

    dados = request.get_json(silent=True) or {}
    email = (dados.get('email') or '').strip()
    telefone = (dados.get('telefone') or '').strip()

    if not email or not telefone:
        return jsonify({'sucesso': False, 'mensagem': 'Informe e-mail pessoal e WhatsApp para contato.'}), 400

    ip_origem = _obter_ip_cliente()

    try:
        if is_jovem:
            item_jovem = dados.get('jovem') or {}
            item_jovem.setdefault('status_validacao', 'PENDENTE_RH')
            sucesso, mensagem, resultado = registrar_inscricao_jovem_aprendiz(
                cracha=int(cracha),
                email=email,
                telefone=telefone,
                dados=item_jovem,
                ip_origem=ip_origem,
            )
        else:
            itens = dados.get('dependentes') or []
            for item in itens:
                item.setdefault('status_validacao', 'PENDENTE_RH')
            sucesso, mensagem, resultado = registrar_inscricao_dependentes(
                cracha=int(cracha),
                email=email,
                telefone=telefone,
                itens=itens,
                ip_origem=ip_origem,
            )

        if not sucesso:
            return jsonify({'sucesso': False, 'mensagem': mensagem}), 400

        session.pop('inscricao_cracha', None)
        session.pop('inscricao_is_jovem', None)

        return jsonify({
            'sucesso': True,
            'mensagem': mensagem,
            'resultado': resultado,
        }), 200
    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao finalizar inscrição: {e}'}), 500