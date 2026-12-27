import re
import time
from flask import Blueprint, jsonify, make_response, redirect, render_template, request, session, url_for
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
from app.services.otp_service import (
    gerar_e_enviar_otp,
    mascarar_email,
    mascarar_telefone,
    obter_status_otp,
    validar_otp,
)
from app.services.s3_docs_service import (
    carregar_catalogo_edital,
    listar_urls_imagens_kits,
    upload_documento_privado,
    validar_arquivo_upload,
)

inscricao_bp = Blueprint('inscricao', __name__)


MAX_CORRECOES_CONTATO_OTP = 3
OTP_SESSAO_EXPIRACAO_SEGUNDOS = 1800  # 30 minutos




def _obter_ip_cliente() -> str:
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or ''


def _limpar_sessao_inscricao() -> None:
    for chave in (
        'inscricao_cracha',
        'inscricao_is_jovem',
        'inscricao_nome',
        'inscricao_email',
        'inscricao_telefone',
        'inscricao_otp_verificado',
        'inscricao_otp_cracha',
        'inscricao_otp_em',
    ):
        session.pop(chave, None)


def _otp_verificado_na_sessao(cracha) -> bool:
    if not cracha:
        return False

    if session.get('inscricao_otp_verificado') is not True:
        return False

    if str(session.get('inscricao_otp_cracha')) != str(cracha):
        return False

    otp_em = session.get('inscricao_otp_em')
    if not otp_em:
        _limpar_sessao_inscricao()
        return False

    try:
        decorrido = int(time.time()) - int(otp_em)
    except (ValueError, TypeError):
        _limpar_sessao_inscricao()
        return False

    if decorrido > OTP_SESSAO_EXPIRACAO_SEGUNDOS:
        _limpar_sessao_inscricao()
        return False

    return True


@inscricao_bp.route('/inscricao', methods=['GET'])
def pagina_inscricao():
    config = obter_configuracao_campanha()
    cracha = session.get('inscricao_cracha')
    otp_verificado = _otp_verificado_na_sessao(cracha)
    continuar_wizard = request.args.get('continuar') == '1' and otp_verificado

    resp = make_response(render_template(
        'inscricao_remanescentes.html',
        inscricoes_abertas=config.inscricoes_abertas,
        mensagem_fechamento=config.mensagem_fechamento or 'As inscrições estão encerradas no momento.',
        campanha_atual=config.campanha_atual,
        ciclo_ano=config.ciclo_ano,
        ano_escolar_referencia=config.ano_escolar_referencia,
        controlar_estoque=config.controlar_estoque_inscricao,
        otp_verificado=otp_verificado,
        continuar_wizard=continuar_wizard,
        contato_email=session.get('inscricao_email', '') if otp_verificado else '',
        contato_telefone=session.get('inscricao_telefone', '') if otp_verificado else '',
    ))

    if continuar_wizard:
        resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        resp.headers['Pragma'] = 'no-cache'
        resp.headers['Expires'] = '0'

    return resp


@inscricao_bp.route('/inscricao/ativar', methods=['GET'])
def pagina_ativar_inscricao():
    cracha = session.get('inscricao_cracha')
    if not cracha:
        return make_response(render_template(
            'ativador_inscricao.html',
            sessao_valida=False,
            email_mascarado='',
            telefone_mascarado='',
            sms_ativo=False,
            cooldown_segundos=0,
            segundos_restantes_expiracao=0,
            bloqueado=False,
            url_inscricao=url_for('inscricao.pagina_inscricao'),
        ))

    # Se já validou o OTP nesta sessão, não deixa voltar para a tela do código
    if _otp_verificado_na_sessao(cracha):
        return redirect(url_for('inscricao.pagina_inscricao') + '?continuar=1')

    try:
        status = obter_status_otp(int(cracha))
    except (ValueError, TypeError):
        status = {}

    email_sessao = session.get('inscricao_email', '')
    tel_sessao = session.get('inscricao_telefone', '')

    resp = make_response(render_template(
        'ativador_inscricao.html',
        sessao_valida=True,
        email_mascarado=status.get('email_mascarado') or mascarar_email(email_sessao),
        telefone_mascarado=status.get('telefone_mascarado') or mascarar_telefone(tel_sessao),
        sms_ativo=bool(status.get('sms_ativo', False)),
        cooldown_segundos=int(status.get('cooldown_segundos', 0) or 0),
        segundos_restantes_expiracao=int(status.get('segundos_restantes_expiracao', 0) or 0),
        bloqueado=bool(status.get('bloqueado', False)),
        url_inscricao=url_for('inscricao.pagina_inscricao'),
    ))
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    return resp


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
    email_contato = (dados.get('email') or '').strip()
    telefone_contato = (dados.get('telefone') or '').strip()

    sucesso, mensagem, payload = autenticar_colaborador_triplo(
        cracha_raw=dados.get('cracha'),
        cpf_raw=dados.get('cpf'),
        data_nasc_raw=dados.get('data_nascimento'),
        ip_origem=_obter_ip_cliente(),
    )

    if not sucesso:
        return jsonify({'sucesso': False, 'mensagem': mensagem}), 400

    cracha_int = int(payload['cracha'])
    session['inscricao_cracha'] = cracha_int
    session['inscricao_is_jovem'] = payload['is_jovem_aprendiz']
    session['inscricao_nome'] = payload.get('nome') or f'Colaborador {cracha_int}'
    session['inscricao_otp_verificado'] = False
    session.pop('inscricao_otp_cracha', None)

    if email_contato:
        session['inscricao_email'] = email_contato
    if telefone_contato:
        session['inscricao_telefone'] = telefone_contato

    exigir_otp = bool(email_contato)
    otp_info = {}
    if exigir_otp:
        link_ativacao = request.host_url.rstrip('/') + url_for('inscricao.pagina_ativar_inscricao')
        otp_ok, otp_msg, otp_info = gerar_e_enviar_otp(
            cracha=cracha_int,
            nome=session['inscricao_nome'],
            email=email_contato,
            telefone=telefone_contato,
            link_ativacao=link_ativacao,
            forcar_reenvio=False,
        )
        if not otp_ok:
            return jsonify({
                'sucesso': False,
                'mensagem': otp_msg,
                'otp': otp_info,
            }), 400

    return jsonify({
        'sucesso': True,
        'mensagem': mensagem,
        'colaborador': payload,
        'exigir_otp': exigir_otp,
        'redirect': url_for('inscricao.pagina_ativar_inscricao') if exigir_otp else None,
        'otp': otp_info,
    }), 200


@inscricao_bp.route('/api/inscricao/validar-otp', methods=['POST'])
def validar_otp_inscricao():
    cracha = session.get('inscricao_cracha')
    if not cracha:
        return jsonify({'sucesso': False, 'mensagem': 'Sessão expirada. Faça a identificação novamente.'}), 401

    dados = request.get_json(silent=True) or request.form or {}
    codigo = str(dados.get('codigo_completo') or dados.get('codigo') or '').strip()

    ok, msg, info = validar_otp(int(cracha), codigo)
    if not ok:
        status_http = 429 if info.get('bloqueado') else 400
        return jsonify({'sucesso': False, 'mensagem': msg, 'otp': info}), status_http

    session['inscricao_otp_verificado'] = True
    session['inscricao_otp_cracha'] = int(cracha)
    session['inscricao_otp_em'] = int(time.time())  # ← marca a hora exata em que o OTP foi validado (para o limite de 30 min)

    if info.get('email_destino'):
        session['inscricao_email'] = info['email_destino']
    if info.get('telefone_destino'):
        session['inscricao_telefone'] = info['telefone_destino']

    return jsonify({
        'sucesso': True,
        'mensagem': msg,
        'redirect': url_for('inscricao.pagina_inscricao') + '?continuar=1',
    }), 200

@inscricao_bp.route('/api/inscricao/sair', methods=['GET', 'POST'])
def sair_inscricao():
    _limpar_sessao_inscricao()
    if request.method == 'POST':
        return jsonify({
            'sucesso': True,
            'mensagem': 'Sessão encerrada com sucesso.',
            'redirect': url_for('inscricao.pagina_inscricao'),
        }), 200
    return redirect(url_for('inscricao.pagina_inscricao'))


@inscricao_bp.route('/api/inscricao/reenviar-otp', methods=['POST'])
def reenviar_otp_inscricao():
    cracha = session.get('inscricao_cracha')
    email = session.get('inscricao_email', '')
    telefone = session.get('inscricao_telefone', '')
    nome = session.get('inscricao_nome') or f'Colaborador {cracha}'

    if not cracha or not email:
        return jsonify({'sucesso': False, 'mensagem': 'Sessão expirada. Faça a identificação novamente.'}), 401

    link_ativacao = request.host_url.rstrip('/') + url_for('inscricao.pagina_ativar_inscricao')
    ok, msg, info = gerar_e_enviar_otp(
        cracha=int(cracha),
        nome=nome,
        email=email,
        telefone=telefone,
        link_ativacao=link_ativacao,
        forcar_reenvio=True,
    )
    if not ok:
        status_http = 429 if (info.get('bloqueado') or info.get('cooldown_segundos')) else 400
        return jsonify({'sucesso': False, 'mensagem': msg, 'otp': info}), status_http

    return jsonify({'sucesso': True, 'mensagem': msg, 'otp': info}), 200


@inscricao_bp.route('/api/inscricao/corrigir-contato-otp', methods=['POST'])
def corrigir_contato_otp_inscricao():
    cracha = session.get('inscricao_cracha')
    if not cracha:
        return jsonify({'sucesso': False, 'mensagem': 'Sessão expirada. Faça a identificação novamente.'}), 401

    chave_tentativas = f'inscricao_otp_correcoes_{cracha}'
    tentativas = int(session.get(chave_tentativas, 0)) + 1
    session[chave_tentativas] = tentativas
    if tentativas > MAX_CORRECOES_CONTATO_OTP:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Limite de correções de contato atingido. Reinicie a identificação.',
        }), 403

    dados = request.get_json(silent=True) or request.form or {}
    novo_email = (dados.get('novo_email') or '').strip().lower()
    novo_telefone = (dados.get('novo_telefone') or session.get('inscricao_telefone') or '').strip()

    if not novo_email or not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', novo_email):
        return jsonify({'sucesso': False, 'mensagem': 'Informe um e-mail pessoal válido.'}), 400

    nome = session.get('inscricao_nome') or f'Colaborador {cracha}'
    link_ativacao = request.host_url.rstrip('/') + url_for('inscricao.pagina_ativar_inscricao')

    ok, msg, info = gerar_e_enviar_otp(
        cracha=int(cracha),
        nome=nome,
        email=novo_email,
        telefone=novo_telefone,
        link_ativacao=link_ativacao,
        forcar_reenvio=False,
    )
    if not ok:
        return jsonify({'sucesso': False, 'mensagem': msg, 'otp': info}), 400

    session['inscricao_email'] = novo_email
    if novo_telefone:
        session['inscricao_telefone'] = novo_telefone
    session.pop(chave_tentativas, None)

    return jsonify({
        'sucesso': True,
        'mensagem': 'E-mail atualizado e novo código enviado!',
        'otp': info,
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

    if not _otp_verificado_na_sessao(cracha):
        return jsonify({'sucesso': False, 'mensagem': 'Confirme o código de ativação enviado por e-mail antes de enviar documentos.'}), 403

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

    if not _otp_verificado_na_sessao(cracha):
        return jsonify({'sucesso': False, 'mensagem': 'Confirme o código de ativação enviado por e-mail antes de finalizar.'}), 403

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
        session.pop('inscricao_nome', None)
        session.pop('inscricao_email', None)
        session.pop('inscricao_telefone', None)
        session.pop('inscricao_otp_verificado', None)
        session.pop('inscricao_otp_cracha', None)

        return jsonify({
            'sucesso': True,
            'mensagem': mensagem,
            'resultado': resultado,
        }), 200
    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao finalizar inscrição: {e}'}), 500