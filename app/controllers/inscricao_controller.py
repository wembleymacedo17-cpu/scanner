import re
import time
from flask import (
    Blueprint,
    Response,
    copy_current_request_context,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    stream_with_context,
    url_for,
)


from app.services.dtl_service import (
    concluir_chave_idempotencia,
    executar_com_retry_lock,
    falhar_chave_idempotencia,
    iniciar_chave_idempotencia,
)


from datetime import datetime, timezone
from app.models.models import db
from app.models.inscricao_models import TentativaValidacaoIA

import json
import queue
import threading
import logging
from app.services.rate_limit_service import verificar_rate_limit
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
    validar_arquivo_upload,baixar_documento_privado
)

from app.services.ia_documentos_service import (
    analisa_certidao_averbacao,
    analisa_declaracao_escolar,
    analisa_doc_complementar,
    analisa_guarda_adocao,
    analisa_guarda_judicial,
    analisa_identidade,
    analisa_tutela_judicial,
    analisa_uniao_estavel,
    compara_nomes_flexivel,
    mensagem_doc_invalido,
    mensagem_erro_tecnico_ia,
    padroniza_texto,
    valida_com_doc_complementar,
    valida_dados_crianca_certidao,
    valida_declaracao_escolar,
    valida_documento_judicial,
    valida_nome_pais_certidao,
)


inscricao_bp = Blueprint('inscricao', __name__)
logger = logging.getLogger(__name__)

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
            'mensagem': 'Não foi possível enviar o documento ao armazenamento. Tente novamente em instantes.',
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

    chave_idempotencia = request.headers.get('X-Idempotency-Key')
    acao_idemp, resp_idemp, status_idemp = iniciar_chave_idempotencia(
        chave=chave_idempotencia,
        endpoint='/api/inscricao/finalizar',
        payload={'cracha': int(cracha), 'is_jovem': is_jovem, 'dados': dados},
        cracha=int(cracha),
    )

    if acao_idemp == 'REPLAY':
        return jsonify(resp_idemp), status_idemp or 200
    if acao_idemp in ('EM_ANDAMENTO', 'CONFLITO_PAYLOAD'):
        return jsonify(resp_idemp), status_idemp or 409

    ip_origem = _obter_ip_cliente()

    def _executar_registro():
        if is_jovem:
            item_jovem = dados.get('jovem') or {}
            item_jovem.setdefault('status_validacao', 'PENDENTE_RH')
            return registrar_inscricao_jovem_aprendiz(
                cracha=int(cracha),
                email=email,
                telefone=telefone,
                dados=item_jovem,
                ip_origem=ip_origem,
            )
        itens = dados.get('dependentes') or []
        for item in itens:
            item.setdefault('status_validacao', 'PENDENTE_RH')
        return registrar_inscricao_dependentes(
            cracha=int(cracha),
            email=email,
            telefone=telefone,
            itens=itens,
            ip_origem=ip_origem,
        )

    try:
        sucesso, mensagem, resultado = executar_com_retry_lock(_executar_registro)

        if not sucesso:
            falhar_chave_idempotencia(chave_idempotencia, 400, mensagem)
            return jsonify({'sucesso': False, 'mensagem': mensagem}), 400

        resposta = {
            'sucesso': True,
            'mensagem': mensagem,
            'resultado': resultado,
        }
        concluir_chave_idempotencia(chave_idempotencia, 200, resposta)

        session.pop('inscricao_cracha', None)
        session.pop('inscricao_is_jovem', None)
        session.pop('inscricao_nome', None)
        session.pop('inscricao_email', None)
        session.pop('inscricao_telefone', None)
        session.pop('inscricao_otp_verificado', None)
        session.pop('inscricao_otp_cracha', None)

        return jsonify(resposta), 200
    except Exception as e:
        mensagem_erro = f'Erro ao finalizar inscrição: {e}'
        falhar_chave_idempotencia(chave_idempotencia, 500, mensagem_erro)
        return jsonify({'sucesso': False, 'mensagem': mensagem_erro}), 500

def _normalizar_chave_tentativa(fluxo: str, nome_dependente: str) -> tuple[str, str]:
    fluxo_limpo = (fluxo or '').strip().upper()[:40]
    nome_slug = padroniza_texto(nome_dependente or 'sem_nome').replace(' ', '_')[:60]
    return fluxo_limpo, nome_slug


def _classificar_codigo_erro_ia(mensagem: str) -> str:
    texto = padroniza_texto(mensagem or '')
    if 'apenas a frente' in texto or 'verso' in texto:
        return 'RG_SO_FRENTE'
    if 'ilegivel' in texto:
        return 'DOC_ILEGIVEL'
    if 'comprovante escolar' in texto:
        if 'ano' in texto and 'fora dos anos' in texto:
            return 'ESCOLAR_ANO_INVALIDO'
        if 'nao confere com o nome' in texto:
            return 'ESCOLAR_NOME_DIVERGENTE'
        return 'ESCOLAR_INVALIDO'
    if 'nome informado nao confere' in texto or 'nao foi possivel identificar o nome da crianca' in texto:
        return 'NOME_DIVERGENTE'
    if 'data de nascimento' in texto:
        return 'DATA_NASC_DIVERGENTE'
    if 'sexo informado' in texto:
        return 'SEXO_DIVERGENTE'
    if 'filiacao' in texto or 'nomes dos pais' in texto or 'pais responsaveis' in texto:
        return 'FILIACAO_DIVERGENTE'
    if 'averbacao' in texto:
        return 'AVERBACAO_INVALIDA'
    if 'uniao estavel' in texto:
        return 'UNIAO_ESTAVEL_INVALIDA'
    if 'judicial' in texto or 'guarda' in texto or 'tutela' in texto:
        return 'JUDICIAL_INVALIDO'
    if 'nao e uma certidao' in texto or 'nao reconhecido' in texto:
        return 'DOC_INVALIDO'
    return f'OUTRO:{texto[:80]}'

def _mapear_alvo_erro_ia(codigo_erro: str, fluxo: str) -> tuple[int, str]:
    mapa = {
        'NOME_DIVERGENTE': (2, 'dep-nome'),
        'DATA_NASC_DIVERGENTE': (2, 'dep-nascimento'),
        'SEXO_DIVERGENTE': (2, 'ben-genero'),
        'RG_SO_FRENTE': (3, 'dropzone-identidade_verso'),
        'ESCOLAR_ANO_INVALIDO': (3, 'dropzone-declaracao_escolar'),
        'ESCOLAR_NOME_DIVERGENTE': (3, 'dropzone-declaracao_escolar'),
        'ESCOLAR_INVALIDO': (3, 'dropzone-declaracao_escolar'),
        'AVERBACAO_INVALIDA': (3, 'dropzone-certidao_averbada'),
        'UNIAO_ESTAVEL_INVALIDA': (3, 'dropzone-uniao_estavel'),
    }
    if codigo_erro in mapa:
        return mapa[codigo_erro]
    if codigo_erro == 'JUDICIAL_INVALIDO':
        if fluxo == 'A3':
            return (3, 'dropzone-doc_judicial')
        if fluxo == 'C1':
            return (3, 'dropzone-guarda_judicial')
        if fluxo == 'C2':
            return (3, 'dropzone-tutela_judicial')
    return (3, 'dropzone-identidade')

def _registrar_falha_ia(cracha: int, fluxo: str, nome_dependente: str, mensagem: str) -> tuple[int, bool, bool]:
    erro_tecnico = mensagem_erro_tecnico_ia(mensagem)
    if erro_tecnico:
        return 0, True, False

    fluxo_limpo, nome_slug = _normalizar_chave_tentativa(fluxo, nome_dependente)
    codigo_erro = _classificar_codigo_erro_ia(mensagem)
    cracha_int = int(cracha)

    try:
        registro = TentativaValidacaoIA.query.filter_by(
            cracha=cracha_int,
            fluxo=fluxo_limpo,
            nome_slug=nome_slug,
        ).first()

        if registro is None:
            registro = TentativaValidacaoIA(
                cracha=cracha_int,
                fluxo=fluxo_limpo,
                nome_slug=nome_slug,
                ultima_mensagem=codigo_erro,
                tentativas=1,
                atualizado_em=datetime.now(timezone.utc),
            )
            db.session.add(registro)
            tentativas = 1
        else:
            if registro.ultima_mensagem == codigo_erro:
                registro.tentativas = int(registro.tentativas or 0) + 1
            else:
                registro.ultima_mensagem = codigo_erro
                registro.tentativas = 1
            registro.atualizado_em = datetime.now(timezone.utc)
            tentativas = registro.tentativas

        db.session.commit()
        return tentativas, False, tentativas >= 2
    except Exception:
        db.session.rollback()
        logger.exception('Erro ao registrar tentativa IA no banco.')
        return 1, False, False


def _limpar_falha_ia(cracha: int, fluxo: str, nome_dependente: str) -> None:
    fluxo_limpo, nome_slug = _normalizar_chave_tentativa(fluxo, nome_dependente)
    try:
        TentativaValidacaoIA.query.filter_by(
            cracha=int(cracha),
            fluxo=fluxo_limpo,
            nome_slug=nome_slug,
        ).delete(synchronize_session=False)
        db.session.commit()
    except Exception:
        db.session.rollback()
        logger.exception('Erro ao limpar tentativa IA no banco.')


def _carregar_doc_s3_do_colaborador(chaves_s3: dict, campo: str, cracha: int) -> tuple[bytes | None, str, str | None]:
    chave = str(chaves_s3.get(campo) or '').strip()
    if not chave:
        return None, '', f'Documento obrigatório ausente: {campo}.'

    if not chave.startswith('docs/') or f'/{int(cracha)}/' not in chave:
        return None, '', 'Chave de documento inválida para esta sessão.'

    conteudo, mime_type = baixar_documento_privado(chave)
    if not conteudo:
        return None, '', f'Não foi possível ler o arquivo {campo} no armazenamento.'

    return conteudo, mime_type, None


@inscricao_bp.route('/api/inscricao/validar-dependente', methods=['POST'])
def validar_dependente():
    cracha = session.get('inscricao_cracha')
    if not cracha:
        return jsonify({'sucesso': False, 'mensagem': 'Sessão expirada. Faça a identificação novamente.'}), 401

    if not _otp_verificado_na_sessao(cracha):
        return jsonify({
            'sucesso': False,
            'mensagem': 'Confirme o código de ativação enviado por e-mail antes de validar documentos.',
        }), 403

    cracha_int = int(cracha)
    is_jovem_sessao = bool(session.get('inscricao_is_jovem', False))
    permitido, espera_rl, msg_rl = verificar_rate_limit(
        chave=f'validar_dep:{cracha_int}',
        cooldown_segundos=5.0,
        max_requisicoes=12,
        janela_segundos=60.0,
    )
    if not permitido:
        return jsonify({
            'sucesso': False,
            'modo_ia': True,
            'mensagem': msg_rl,
            'erro_tecnico': True,
            'rate_limited': True,
            'retry_after': espera_rl,
            'liberar_revisao_rh': False,
        }), 429

    config = obter_configuracao_campanha()
    dados = request.get_json(silent=True) or {}

    fluxo = (dados.get('fluxo') or '').strip().upper()
    nome_dependente = (dados.get('nome_dependente') or '').strip()
    data_nasc_raw = (dados.get('data_nascimento') or '').strip()
    genero = (dados.get('genero') or '').strip()
    chaves_s3 = dados.get('chaves_s3') or {}
    solicitar_revisao_rh = bool(dados.get('solicitar_revisao_rh', False))
    nome_colaborador = session.get('inscricao_nome') or ''
    usar_stream = 'text/event-stream' in (request.headers.get('Accept') or '')

    if not fluxo:
        return jsonify({'sucesso': False, 'mensagem': 'Fluxo de inscrição não informado.'}), 400

    fluxos_jovem = {'ESTAGIARIO', 'JOVEM_APRENDIZ'}
    if is_jovem_sessao and fluxo not in fluxos_jovem:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Seu perfil permite apenas o fluxo Jovens / Estagiários / Menores Aprendizes.',
        }), 403
    if not is_jovem_sessao and fluxo in fluxos_jovem:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Este fluxo é exclusivo para Jovens / Estagiários / Menores Aprendizes.',
        }), 403

    if not config.usar_ia_automatica:
        return jsonify({
            'sucesso': True,
            'modo_ia': False,
            'status_validacao': 'PENDENTE_RH',
            'mensagem': 'Validação automática desativada. O cadastro seguirá para conferência do RH.',
            'liberar_revisao_rh': False,
        }), 200

    data_nasc = parse_data_nascimento(data_nasc_raw) if data_nasc_raw else None
    if fluxo not in fluxos_jovem and (not nome_dependente or data_nasc is None):
        return jsonify({
            'sucesso': False,
            'mensagem': 'Informe o nome completo e a data de nascimento válida antes de validar os documentos.',
        }), 400

    ciclo_ano = config.ciclo_ano
    ano_escolar_ref = config.ano_escolar_referencia

    def executar_pipeline(emitir):
        def responder_falha(mensagem: str, forcar_revisao_rh: bool = False):
            if forcar_revisao_rh:
                return {
                    'sucesso': True,
                    'modo_ia': True,
                    'status_validacao': 'PENDENTE_RH',
                    'mensagem': mensagem,
                    'requer_revisao_rh': True,
                    'liberar_revisao_rh': False,
                }, 200

            codigo_erro = _classificar_codigo_erro_ia(mensagem)
            passo_alvo, campo_alvo = _mapear_alvo_erro_ia(codigo_erro, fluxo)
            tentativas, erro_tecnico, liberar_bypass = _registrar_falha_ia(cracha_int, fluxo, nome_dependente, mensagem)
            if solicitar_revisao_rh and liberar_bypass and not erro_tecnico:
                _limpar_falha_ia(cracha_int, fluxo, nome_dependente)
                return {
                    'sucesso': True,
                    'modo_ia': True,
                    'status_validacao': 'PENDENTE_RH',
                    'mensagem': 'Cadastro encaminhado para revisão manual do RH.',
                    'motivo_reprova_ia': mensagem,
                    'liberar_revisao_rh': False,
                }, 200

            status_http = 503 if erro_tecnico else 422
            return {
                'sucesso': False,
                'modo_ia': True,
                'mensagem': mensagem,
                'codigo_erro': codigo_erro,
                'passo_alvo': None if erro_tecnico else passo_alvo,
                'campo_alvo': None if erro_tecnico else campo_alvo,
                'erro_tecnico': erro_tecnico,
                'tentativas': tentativas,
                'liberar_revisao_rh': liberar_bypass,
            }, status_http

        if fluxo in fluxos_jovem:
            emitir({'etapa': 'preparando', 'mensagem': 'Carregando documentos enviados...'})
            if chaves_s3.get('identidade_frente') or chaves_s3.get('identidade_verso'):
                if not chaves_s3.get('identidade_frente') or not chaves_s3.get('identidade_verso'):
                    return responder_falha('Para RG/CIN, envie tanto a foto da frente quanto a foto do verso.')
                f_bytes, f_mime, err_f = _carregar_doc_s3_do_colaborador(chaves_s3, 'identidade_frente', cracha_int)
                v_bytes, v_mime, err_v = _carregar_doc_s3_do_colaborador(chaves_s3, 'identidade_verso', cracha_int)
                if err_f or err_v:
                    return {'sucesso': False, 'mensagem': err_f or err_v}, 400
                arquivos_identidade = [(f_bytes, f_mime), (v_bytes, v_mime)]
            else:
                i_bytes, i_mime, err_i = _carregar_doc_s3_do_colaborador(chaves_s3, 'identidade', cracha_int)
                if err_i:
                    return {'sucesso': False, 'mensagem': err_i}, 400
                arquivos_identidade = [(i_bytes, i_mime)]

            decl_bytes, decl_mime, erro_decl = _carregar_doc_s3_do_colaborador(chaves_s3, 'declaracao_escolar', cracha_int)
            if erro_decl:
                return {'sucesso': False, 'mensagem': erro_decl}, 400

            dados_id, err_id = analisa_identidade(arquivos_identidade, on_status=emitir)
            if err_id:
                return responder_falha(err_id)
            if not dados_id or not dados_id.get('documento_valido'):
                return responder_falha(mensagem_doc_invalido(dados_id, 'um RG/CIN ou Certidão de Nascimento válido'))
            if dados_id.get('legivel') is False:
                return responder_falha('O documento de identidade está ilegível. Envie uma foto ou PDF mais nítido.')
            if dados_id.get('lado_detectado') == 'frente' and not dados_id.get('possui_filiacao'):
                return responder_falha(
                    'Recebemos apenas a frente do RG/CIN. Envie também a foto do verso (onde constam o nome dos pais e a data de nascimento).'
                )

            nome_titular_doc = (dados_id.get('nome_crianca') or '').strip()
            nome_ref_jovem = nome_colaborador or nome_dependente
            if nome_ref_jovem and nome_titular_doc and not compara_nomes_flexivel(nome_ref_jovem, nome_titular_doc):
                return responder_falha(
                    f'O nome no documento ({nome_titular_doc}) não confere com o titular ({nome_ref_jovem}).'
                )

            dados_decl, err_ia = analisa_declaracao_escolar(
                decl_bytes,
                decl_mime,
                ciclo_ano=ciclo_ano,
                ano_escolar_referencia=ano_escolar_ref,
                on_status=emitir,
            )
            if err_ia:
                return responder_falha(err_ia)

            emitir({'etapa': 'conferindo', 'mensagem': 'Conferindo comprovante de matrícula / boletim e ano letivo...'})
            ok_decl, msg_decl = valida_declaracao_escolar(
                dados_decl,
                nome_referencia=nome_titular_doc or nome_ref_jovem,
                ciclo_ano=ciclo_ano,
                ano_escolar_referencia=ano_escolar_ref,
            )
            if not ok_decl:
                return responder_falha(msg_decl)

            _limpar_falha_ia(cracha_int, fluxo, nome_dependente)
            return {
                'sucesso': True,
                'modo_ia': True,
                'status_validacao': 'APROVADO_IA',
                'mensagem': 'Documentos validados automaticamente com sucesso!',
                'dados_extraidos': {'identidade': dados_id, 'declaracao': dados_decl},
            }, 200

        emitir({'etapa': 'preparando', 'mensagem': 'Carregando documentos enviados...'})
        arquivos_identidade = []
        if chaves_s3.get('identidade_frente') or chaves_s3.get('identidade_verso'):
            if not chaves_s3.get('identidade_frente') or not chaves_s3.get('identidade_verso'):
                return responder_falha('Para RG/CIN, envie tanto a foto da frente quanto a foto do verso.')
            f_bytes, f_mime, err_f = _carregar_doc_s3_do_colaborador(chaves_s3, 'identidade_frente', cracha_int)
            v_bytes, v_mime, err_v = _carregar_doc_s3_do_colaborador(chaves_s3, 'identidade_verso', cracha_int)
            if err_f or err_v:
                return {'sucesso': False, 'mensagem': err_f or err_v}, 400
            arquivos_identidade = [(f_bytes, f_mime), (v_bytes, v_mime)]
        elif chaves_s3.get('certidao_averbada') and fluxo == 'A2':
            a_bytes, a_mime, err_a = _carregar_doc_s3_do_colaborador(chaves_s3, 'certidao_averbada', cracha_int)
            if err_a:
                return {'sucesso': False, 'mensagem': err_a}, 400
            arquivos_identidade = [(a_bytes, a_mime)]
        elif chaves_s3.get('doc_judicial') and fluxo == 'A3':
            j_bytes, j_mime, err_j = _carregar_doc_s3_do_colaborador(chaves_s3, 'doc_judicial', cracha_int)
            if err_j:
                return {'sucesso': False, 'mensagem': err_j}, 400
            arquivos_identidade = [(j_bytes, j_mime)]
        else:
            i_bytes, i_mime, err_i = _carregar_doc_s3_do_colaborador(chaves_s3, 'identidade', cracha_int)
            if err_i:
                return {'sucesso': False, 'mensagem': err_i}, 400
            arquivos_identidade = [(i_bytes, i_mime)]

        decl_bytes, decl_mime, erro_decl = _carregar_doc_s3_do_colaborador(chaves_s3, 'declaracao_escolar', cracha_int)
        if erro_decl:
            return {'sucesso': False, 'mensagem': erro_decl}, 400

        dados_extraidos = {}

        if fluxo == 'A2':
            dados_av, err_av = analisa_certidao_averbacao(arquivos_identidade[0][0], arquivos_identidade[0][1], on_status=emitir)
            if err_av:
                return responder_falha(err_av)
            if not dados_av.get('documento_valido'):
                return responder_falha(mensagem_doc_invalido(dados_av, 'uma Certidão de Nascimento com averbação de adoção'))
            if dados_av.get('legivel') is False:
                return responder_falha('A Certidão com averbação está ilegível. Envie uma foto ou PDF mais nítido.')
            if not dados_av.get('tem_averbacao_adocao'):
                return responder_falha('Não foi identificada averbação de adoção na certidão enviada.')
            pais_av = dados_av.get('nomes_pais_responsaveis') or []
            if not any(compara_nomes_flexivel(nome_colaborador, p) for p in pais_av):
                return responder_falha(f'O nome do colaborador ({nome_colaborador}) não confere com os pais/responsáveis na averbação.')
            nome_ref = dados_av.get('nome_crianca') or nome_dependente
            dados_extraidos['identidade'] = dados_av

        elif fluxo == 'A3':
            dados_jud, err_jud = analisa_guarda_adocao(arquivos_identidade[0][0], arquivos_identidade[0][1], on_status=emitir)
            if err_jud:
                return responder_falha(err_jud)
            ok_jud, msg_jud, rev_rh = valida_documento_judicial(
                dados_jud,
                nome_colaborador=nome_colaborador,
                campo_responsavel='nome_guardiao',
                exigir_fins_adocao=True,
            )
            if rev_rh:
                return responder_falha(msg_jud, forcar_revisao_rh=True)
            if not ok_jud:
                return responder_falha(msg_jud)
            nome_ref = dados_jud.get('nome_crianca') or nome_dependente
            dados_extraidos['doc_judicial'] = dados_jud

        else:
            dados_id, err_id = analisa_identidade(arquivos_identidade, on_status=emitir)
            if err_id:
                return responder_falha(err_id)
            emitir({'etapa': 'conferindo', 'mensagem': 'Conferindo nome, data de nascimento e filiação...'})
            ok_id, msg_id = valida_dados_crianca_certidao(dados_id, nome_dependente, data_nasc, genero)
            if not ok_id:
                return responder_falha(msg_id)
            if fluxo == 'A1':
                ok_pai, msg_pai = valida_nome_pais_certidao(dados_id, nome_colaborador)
                if not ok_pai:
                    return responder_falha(msg_pai)
            nome_ref = dados_id.get('nome_crianca') or nome_dependente
            dados_extraidos['identidade'] = dados_id

        if fluxo == 'B1':
            u_bytes, u_mime, err_u = _carregar_doc_s3_do_colaborador(chaves_s3, 'uniao_estavel', cracha_int)
            if err_u:
                return {'sucesso': False, 'mensagem': err_u}, 400
            dados_u, err_ia_u = analisa_uniao_estavel(u_bytes, u_mime, on_status=emitir)
            if err_ia_u:
                return responder_falha(err_ia_u)
            if not dados_u.get('documento_valido'):
                return responder_falha(mensagem_doc_invalido(dados_u, 'uma declaração de União Estável válida'))
            if not dados_u.get('firma_reconhecida') or not dados_u.get('cartorio_valido'):
                return responder_falha('A declaração de União Estável precisa estar com firma reconhecida em cartório.')
            dados_extraidos['uniao_estavel'] = dados_u

        elif fluxo == 'B2':
            c_bytes, c_mime, err_c = _carregar_doc_s3_do_colaborador(chaves_s3, 'casamento', cracha_int)
            if err_c:
                return {'sucesso': False, 'mensagem': err_c}, 400
            dados_c, err_ia_c = analisa_doc_complementar(c_bytes, c_mime, on_status=emitir)
            if err_ia_c:
                return responder_falha(err_ia_c)
            ok_c, msg_c = valida_com_doc_complementar(
                dados_c,
                nome_colaborador,
                dados_extraidos.get('identidade', {}).get('nome_mae')
                or dados_extraidos.get('identidade', {}).get('nome_pai')
                or nome_colaborador,
            )
            if not ok_c:
                return responder_falha(msg_c)
            dados_extraidos['casamento'] = dados_c

        elif fluxo == 'C1':
            g_bytes, g_mime, err_g = _carregar_doc_s3_do_colaborador(chaves_s3, 'guarda_judicial', cracha_int)
            if err_g:
                return {'sucesso': False, 'mensagem': err_g}, 400
            dados_g, err_ia_g = analisa_guarda_judicial(g_bytes, g_mime, on_status=emitir)
            if err_ia_g:
                return responder_falha(err_ia_g)
            ok_g, msg_g, rev_rh = valida_documento_judicial(dados_g, nome_colaborador, campo_responsavel='nome_guardiao', exigir_fins_adocao=False)
            if rev_rh:
                return responder_falha(msg_g, forcar_revisao_rh=True)
            if not ok_g:
                return responder_falha(msg_g)
            dados_extraidos['guarda_judicial'] = dados_g

        elif fluxo == 'C2':
            t_bytes, t_mime, err_t = _carregar_doc_s3_do_colaborador(chaves_s3, 'tutela_judicial', cracha_int)
            if err_t:
                return {'sucesso': False, 'mensagem': err_t}, 400
            dados_t, err_ia_t = analisa_tutela_judicial(t_bytes, t_mime, on_status=emitir)
            if err_ia_t:
                return responder_falha(err_ia_t)
            ok_t, msg_t, rev_rh = valida_documento_judicial(dados_t, nome_colaborador, campo_responsavel='nome_tutor', exigir_fins_adocao=False)
            if rev_rh:
                return responder_falha(msg_t, forcar_revisao_rh=True)
            if not ok_t:
                return responder_falha(msg_t)
            dados_extraidos['tutela_judicial'] = dados_t

        dados_decl, err_decl_ia = analisa_declaracao_escolar(
            decl_bytes,
            decl_mime,
            ciclo_ano=ciclo_ano,
            ano_escolar_referencia=ano_escolar_ref,
            on_status=emitir,
        )
        if err_decl_ia:
            return responder_falha(err_decl_ia)

        emitir({'etapa': 'conferindo', 'mensagem': 'Conferindo comprovante escolar e ano letivo...'})
        ok_decl, msg_decl = valida_declaracao_escolar(
            dados_decl,
            nome_referencia=nome_ref,
            ciclo_ano=ciclo_ano,
            ano_escolar_referencia=ano_escolar_ref,
        )
        if not ok_decl:
            return responder_falha(msg_decl)

        dados_extraidos['declaracao'] = dados_decl
        _limpar_falha_ia(cracha_int, fluxo, nome_dependente)

        return {
            'sucesso': True,
            'modo_ia': True,
            'status_validacao': 'APROVADO_IA',
            'mensagem': 'Documentos validados automaticamente com sucesso!',
            'dados_extraidos': dados_extraidos,
        }, 200

    if not usar_stream:
        payload, status_http = executar_pipeline(lambda _: None)
        return jsonify(payload), status_http

    fila_eventos: queue.Queue = queue.Queue()

    @copy_current_request_context
    def worker():
        try:
            payload, status_http = executar_pipeline(lambda ev: fila_eventos.put(('status', ev)))
            fila_eventos.put(('resultado', {'http_status': status_http, 'payload': payload}))
        except Exception as exc:
            logger.exception('Erro inesperado na validação IA: %s', exc)
            fila_eventos.put((
                'resultado',
                {
                    'http_status': 500,
                    'payload': {
                        'sucesso': False,
                        'modo_ia': True,
                        'erro_tecnico': True,
                        'mensagem': 'Ocorreu um erro interno ao validar os documentos. Tente novamente em instantes.',
                    },
                },
            ))
        finally:
            try:
                db.session.remove()
            except Exception:
                pass
            fila_eventos.put(('fim', None))

    threading.Thread(target=worker, daemon=True).start()

    def gerar_sse():
        inicio = time.monotonic()
        timeout_total = 115.0
        while True:
            if (time.monotonic() - inicio) > timeout_total:
                erro_timeout = {
                    'http_status': 504,
                    'payload': {
                        'sucesso': False,
                        'modo_ia': True,
                        'erro_tecnico': True,
                        'mensagem': 'A validação demorou mais que o esperado. Por favor, tente novamente em alguns instantes.',
                    },
                }
                yield f"event: resultado\ndata: {json.dumps(erro_timeout, ensure_ascii=False)}\n\n"
                break
            try:
                tipo, conteudo = fila_eventos.get(timeout=4.0)
            except queue.Empty:
                yield ': keepalive\n\n'
                continue
            if tipo == 'fim':
                break
            yield f"event: {tipo}\ndata: {json.dumps(conteudo, ensure_ascii=False)}\n\n"

    return Response(
        stream_with_context(gerar_sse()),
        mimetype='text/event-stream',
        headers={
            'Cache-Control': 'no-cache, no-store, must-revalidate',
            'X-Accel-Buffering': 'no',
            'Connection': 'keep-alive',
        },
    )