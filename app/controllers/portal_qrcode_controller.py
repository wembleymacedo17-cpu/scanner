import re
from flask import Blueprint, jsonify, render_template, request, send_file
from app.services.qrcode_service import (
    buscar_retirada_por_codigo,
    consultar_retirada_por_cracha_e_cpf,
    gerar_qrcode_bytes,
)

from datetime import datetime, timezone
from app.models import InscricaoDependente, LogAuditoriaInscricao, db
from app.services.dtl_service import transacao_dtl
from app.services.ia_documentos_service import (
    analisa_declaracao_escolar,
    valida_declaracao_escolar,
)
from app.services.s3_docs_service import (
    upload_documento_privado,
    validar_arquivo_upload,
)

from app.models import InscricaoDependente, LogAuditoriaInscricao, RetiradaDependente, db
from app.services.campanha_config_service import obter_configuracao_campanha


portal_qrcode_bp = Blueprint('portal_qrcode', __name__)


@portal_qrcode_bp.route('/meu-qrcode', methods=['GET'])
def pagina_meu_qrcode():
    """Página pública para o colaborador consultar e baixar o próprio QR Code."""
    return render_template('portal_qrcode.html')


@portal_qrcode_bp.route('/api/publico/consultar-qrcode', methods=['POST'])
def consultar_qrcode_publico():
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

    cracha_int = int(cracha_raw)
    dados = consultar_retirada_por_cracha_e_cpf(cracha_int, cpf_digitos)
    if not dados:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Nenhum kit encontrado para o crachá e CPF informados.'
        }), 404

    reg_dep = RetiradaDependente.query.filter_by(codigo_retirada=dados['codigo_retirada']).first()
    config = obter_configuracao_campanha()
    id_edital_alvo = reg_dep.id_edital if (reg_dep and reg_dep.id_edital) else config.id_edital_ativo
    dados['id_edital'] = id_edital_alvo
    dados['origem_campanha'] = (reg_dep.origem_campanha if reg_dep else None) or config.campanha_atual

    filtros_creche = [
        InscricaoDependente.id_colaborador == cracha_int,
        InscricaoDependente.condicao_especial == 'CRECHE_SEM_MATRICULA',
        InscricaoDependente.exige_comprovante_balcao.is_(True),
        InscricaoDependente.status_validacao.notin_(['REPROVADO_RH', 'RECICLADO_DESLIGADO']),
    ]
    if id_edital_alvo:
        filtros_creche.append(InscricaoDependente.id_edital == id_edital_alvo)

    pendencias_creche = (
        InscricaoDependente.query
        .filter(*filtros_creche)
        .order_by(InscricaoDependente.id_inscricao.asc())
        .all()
    )

    dados['pendencias_matricula_creche'] = [
        {
            'id_inscricao': p.id_inscricao,
            'id_edital': p.id_edital,
            'campanha': p.campanha,
            'nome_filho': p.nome_filho,
            'escolaridade': p.escolaridade,
            'ano_escola': p.ano_escola,
            'modelo_kit_escolhido': p.modelo_kit_escolhido,
            'status_validacao': p.status_validacao,
        }
        for p in pendencias_creche
    ]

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

@portal_qrcode_bp.route('/api/publico/creche/enviar-matricula', methods=['POST'])
def enviar_matricula_creche_publico():
    cracha_raw = str(request.form.get('cracha', '')).strip()
    cpf_digitos = re.sub(r'\D', '', str(request.form.get('cpf', '')))
    id_inscricao_raw = str(request.form.get('id_inscricao', '')).strip()

    if not cracha_raw.isdigit() or len(cpf_digitos) != 11 or not id_inscricao_raw.isdigit():
        return jsonify({
            'sucesso': False,
            'mensagem': 'Dados inválidos para envio do comprovante.'
        }), 400

    cracha_int = int(cracha_raw)
    id_inscricao = int(id_inscricao_raw)

    if not consultar_retirada_por_cracha_e_cpf(cracha_int, cpf_digitos):
        return jsonify({
            'sucesso': False,
            'mensagem': 'Crachá e CPF não conferem.'
        }), 403

    if 'arquivo' not in request.files:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Selecione o arquivo do comprovante de matrícula.'
        }), 400

    arquivo = request.files['arquivo']
    ok_arq, erro_arq = validar_arquivo_upload(arquivo)
    if not ok_arq:
        return jsonify({'sucesso': False, 'mensagem': erro_arq}), 400

    insc = (
        InscricaoDependente.query
        .filter_by(
            id_inscricao=id_inscricao,
            id_colaborador=cracha_int,
            condicao_especial='CRECHE_SEM_MATRICULA',
        )
        .first()
    )
    if not insc:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Inscrição condicional não encontrada.'
        }), 404

    if not insc.exige_comprovante_balcao:
        return jsonify({
            'sucesso': True,
            'mensagem': 'Comprovante de matrícula já validado anteriormente.',
        }), 200

    file_bytes = arquivo.read()
    nome_original = arquivo.filename or 'matricula.pdf'
    mime_type = arquivo.mimetype or 'application/octet-stream'

    chave_s3 = upload_documento_privado(
        file_bytes=file_bytes,
        nome_original=nome_original,
        mime_type=mime_type,
        codigo_edital=insc.campanha,
        cracha=cracha_int,
        tipo_doc='matricula_creche',
    )
    if not chave_s3:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Não foi possível salvar o arquivo no servidor. Tente novamente.'
        }), 500

    config = obter_configuracao_campanha()
    ciclo_ano = insc.ciclo_ano or config.ciclo_ano
    ano_escolar_ref = config.ano_escolar_referencia

    try:
        dados_decl, err_ia = analisa_declaracao_escolar(
            file_bytes,
            mime_type,
            ciclo_ano=ciclo_ano,
            ano_escolar_referencia=ano_escolar_ref,
        )
    except Exception:
        return jsonify({
            'sucesso': False,
            'erro_tecnico': True,
            'mensagem': 'Instabilidade temporária ao validar o documento. Tente novamente em instantes ou apresente na entrega.'
        }), 503

    if err_ia:
        return jsonify({
            'sucesso': False,
            'erro_tecnico': True,
            'mensagem': err_ia
        }), 503

    try:
        valido, msg_validacao = valida_declaracao_escolar(
            dados_decl,
            nome_referencia=insc.nome_filho,
            ciclo_ano=ciclo_ano,
            ano_escolar_referencia=ano_escolar_ref,
        )
    except Exception:
        return jsonify({
            'sucesso': False,
            'erro_tecnico': True,
            'mensagem': 'Instabilidade temporária ao conferir os dados do documento. Tente novamente em instantes.'
        }), 503

    if not valido:
        return jsonify({
            'sucesso': False,
            'mensagem': msg_validacao or 'O documento enviado não pôde ser validado como comprovante de matrícula válido.'
        }), 422

    try:
        with transacao_dtl('creche_enviar_matricula_meu_qrcode') as sessao:
            insc_lock = (
                sessao.query(InscricaoDependente)
                .filter_by(id_inscricao=id_inscricao)
                .with_for_update()
                .first()
            )
            if not insc_lock:
                return jsonify({'sucesso': False, 'mensagem': 'Inscrição não encontrada.'}), 404

            insc_lock.exige_comprovante_balcao = False
            insc_lock.url_comprovante_balcao_s3 = chave_s3
            insc_lock.comprovante_conferido_por = 'IA_MEU_QRCODE'
            insc_lock.comprovante_conferido_em = datetime.now(timezone.utc)

            docs_atuais = list(insc_lock.urls_documentos_s3 or [])
            docs_atuais.append({
                'tipo': 'declaracao_escolar',
                'chave_s3': chave_s3,
                'nome': nome_original,
            })
            insc_lock.urls_documentos_s3 = docs_atuais

            sessao.add(LogAuditoriaInscricao(
                id_edital=insc_lock.id_edital,
                cracha=cracha_int,
                acao='CRECHE_MATRICULA_ENVIADA_IA',
                detalhes=f'Dependente {insc_lock.nome_filho} regularizou matrícula antecipadamente via /meu-qrcode.',
            ))
    except Exception as exc:
        return jsonify({
            'sucesso': False,
            'mensagem': f'Erro ao registrar comprovação: {exc}'
        }), 500

    return jsonify({
        'sucesso': True,
        'id_inscricao': id_inscricao,
        'mensagem': f'Comprovante de matrícula de {insc.nome_filho} validado! Não será necessário apresentar no balcão.',
    }), 200