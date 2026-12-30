import copy
import csv
import math
import re
import time
from datetime import datetime, timedelta, timezone
from io import StringIO
from app.services.campanha_config_service import obter_configuracao_campanha
import pandas as pd
from flask import Blueprint, Response, jsonify, request, session
from sqlalchemy import String, cast, func, or_
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm.attributes import flag_modified

from app.models import (
    Colaborador,
    EstoqueKit,
    HistoricoBaixa,
    InscricaoDependente,
    LogAuditoriaInscricao,
    MovimentacaoEstoque,
    RetiradaDependente,
    RetiradaJovemAprendiz,
    Usuario,
    db,
)

from app.models.inscricao_models import TentativaValidacaoIA
from app.services.acesso_service import carregar_dados_sessao_perfil
from app.services.dtl_service import (
    concluir_chave_idempotencia,
    executar_com_retry_lock,
    falhar_chave_idempotencia,
    iniciar_chave_idempotencia,
    transacao_dtl,
)
from app.services.estoque_service import MODELOS_OFICIAIS, recalibrar_estoque
from app.services.ia_documentos_service import (
    analisa_declaracao_escolar,
    padroniza_texto,
    valida_declaracao_escolar,
)
from app.services.s3_docs_service import (
    upload_documento_privado,
    validar_arquivo_upload,
)

api_bp = Blueprint('api', __name__, url_prefix='/api')








@api_bp.route('/logout', methods=['POST', 'GET'])
def logout_api():
    """
    Invalida a sessão ativa do usuário no banco APENAS se o token no banco
    ainda pertencer a esta sessão (evitando apagar o login de outro dispositivo).
    """
    user_id = session.get('usuario_id')
    token_local = session.get('session_token')

    if user_id and token_local:
        user = Usuario.query.get(user_id)
        # Só zera o token no banco se ele ainda for o token deste dispositivo!
        if user and user.session_token == token_local:
            user.session_token = None
            db.session.commit()

    session.clear()
    return jsonify({'sucesso': True, 'mensagem': 'Sessão encerrada com sucesso.'}), 200


def extrair_nomes_dependentes(resumo_str):
    """Auxiliar para extrair apenas os nomes dos dependentes para o autocomplete."""
    if not resumo_str:
        return []
    
    partes = resumo_str.split('|')
    nomes = []
    
    for parte in partes:
        parte_strip = parte.strip()
        texto_upper = parte_strip.upper()
        
        if "ÓRFÃOS" in texto_upper or "ORFAOS" in texto_upper or "AUTOMÁTICOS" in texto_upper or "AUTOMATICOS" in texto_upper:
            if ":" in parte_strip:
                sub = parte_strip.split(":")[1].strip()
            else:
                sub = parte_strip.replace("Kits Automáticos (Órfãos)", "").replace("Kits Automáticos", "").strip()
            sub_nomes = [n.strip() for n in sub.split(',') if n.strip()]
            nomes.extend(sub_nomes)
        else:
            pedacos = parte_strip.split('-')
            if pedacos and pedacos[0].strip():
                nomes.append(pedacos[0].strip())
                
    return nomes


@api_bp.route('/login', methods=['POST'])
def login_api():
    data = request.json or {}
    email = data.get('email', '').strip().lower()
    senha = data.get('senha', '').strip()

    if not email or not senha:
        return jsonify({'sucesso': False, 'mensagem': 'Preencha todos os campos.'}), 400

    db.session.expire_all()
    user = Usuario.query.filter_by(email=email, ativo=True).first()
    if not user or not user.checar_senha(senha):
        return jsonify({'sucesso': False, 'mensagem': 'E-mail ou senha incorretos.'}), 401

    novo_token = user.gerar_novo_session_token()
    db.session.commit()

    dados_perfil = carregar_dados_sessao_perfil(user)

    session.clear()
    session.permanent = True

    session['usuario_id'] = user.id_usuario
    session['usuario_nome'] = user.nome
    session['usuario_email'] = user.email
    session['usuario_perfil'] = dados_perfil['usuario_perfil']
    session['usuario_perfil_id'] = dados_perfil['usuario_perfil_id']
    session['usuario_perfil_nome'] = dados_perfil['usuario_perfil_nome']
    session['usuario_permissoes'] = dados_perfil['usuario_permissoes']
    session['usuario_is_superadmin'] = dados_perfil['usuario_is_superadmin']
    session['session_token'] = novo_token
    session['ultimo_check_sessao'] = time.time()

    return jsonify({
        'sucesso': True,
        'mensagem': 'Login efetuado com sucesso!',
        'usuario': user.to_dict()
    }), 200


@api_bp.route('/criar-usuario', methods=['POST'])
def criar_usuario():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado. Apenas gestores podem cadastrar usuários.'}), 403

    data = request.json or {}
    nome = data.get('nome', '').strip()
    email = data.get('email', '').strip().lower()
    senha = data.get('senha', '').strip()
    perfil = data.get('perfil', 'OPERADOR').upper()

    if not nome or not email or not senha:
        return jsonify({'sucesso': False, 'mensagem': 'Todos os campos são obrigatórios.'}), 400

    if Usuario.query.filter_by(email=email).first():
        return jsonify({'sucesso': False, 'mensagem': 'Já existe um usuário cadastrado com este e-mail.'}), 400

    novo_user = Usuario(nome=nome, email=email, perfil=perfil)
    novo_user.set_senha(senha)
    db.session.add(novo_user)
    db.session.commit()

    return jsonify({'sucesso': True, 'mensagem': 'Usuário cadastrado com sucesso!'}), 201


@api_bp.route('/autocompletar', methods=['GET'])
def autocompletar_nome():
    query = request.args.get('q', '').strip()
    if not query or len(query) < 2:
        return jsonify({'sucesso': True, 'sugestoes': []}), 200

    termo_like = f"%{query}%"
    sugestoes = []

    deps = RetiradaDependente.query.with_entities(
        RetiradaDependente.codigo_retirada,
        RetiradaDependente.id_colaborador,
        RetiradaDependente.nome_colaborador,
        RetiradaDependente.resumo_kits
    ).filter(
        or_(
            RetiradaDependente.nome_colaborador.ilike(termo_like),
            RetiradaDependente.resumo_kits.ilike(termo_like),
            cast(RetiradaDependente.id_colaborador, String).ilike(termo_like)
        )
    ).limit(8).all()

    for d in deps:
        sugestoes.append({
            'codigo_retirada': d.codigo_retirada,
            'id_colaborador': d.id_colaborador,
            'nome_colaborador': d.nome_colaborador or "NÃO INFORMADO",
            'dependentes': extrair_nomes_dependentes(d.resumo_kits),
            'tipo_publico': 'Dependente'
        })

    limite_restante = 8 - len(sugestoes)
    if limite_restante > 0:
        jovens = RetiradaJovemAprendiz.query.filter(
            or_(
                RetiradaJovemAprendiz.resumo_kits.ilike(termo_like),
                cast(RetiradaJovemAprendiz.id_colaborador, String).ilike(termo_like)
            )
        ).limit(limite_restante).all()

        for j in jovens:
            nome_jovem = j.extrair_nome_jovem()
            sugestoes.append({
                'codigo_retirada': j.codigo_retirada,
                'id_colaborador': j.id_colaborador,
                'nome_colaborador': nome_jovem,
                'dependentes': [nome_jovem],
                'tipo_publico': 'Jovem Aprendiz'
            })

    return jsonify({'sucesso': True, 'sugestoes': sugestoes}), 200



def sincronizar_detalhes_com_historico(reg):
    """
    Garante que os modelos exibidos no cartão reflitam com precisão
    o que está gravado no HistoricoBaixa oficial.
    """
    if not reg or not reg.codigo_retirada:
        return

    baixas = HistoricoBaixa.query.filter_by(codigo_retirada=reg.codigo_retirada).all()
    if not baixas:
        return

    detalhes = copy.deepcopy(dict(reg.detalhes_entregas or {}))
    precisa_salvar = False

    for b in baixas:
        chave = f"kit_{b.index_kit}"
        if chave in detalhes and isinstance(detalhes[chave], dict):
            if detalhes[chave].get('modelo') != b.modelo_baixa:
                detalhes[chave]['modelo'] = b.modelo_baixa
                detalhes[chave]['entregue'] = True
                precisa_salvar = True

    if precisa_salvar:
        reg.detalhes_entregas = detalhes
        flag_modified(reg, 'detalhes_entregas')
        db.session.commit()


def _buscar_pendencias_creche_balcao(id_colaborador: int, id_edital: int | None = None) -> list[dict]:
    consulta = InscricaoDependente.query.filter(
        InscricaoDependente.id_colaborador == int(id_colaborador),
        InscricaoDependente.condicao_especial == 'CRECHE_SEM_MATRICULA',
        InscricaoDependente.exige_comprovante_balcao.is_(True),
        InscricaoDependente.status_validacao.notin_(['REPROVADO_RH', 'RECICLADO_DESLIGADO']),
    )
    if id_edital:
        consulta = consulta.filter(InscricaoDependente.id_edital == int(id_edital))

    pendencias = consulta.order_by(InscricaoDependente.id_inscricao.asc()).all()
    return [
        {
            'id_inscricao': p.id_inscricao,
            'nome_filho': p.nome_filho,
            'escolaridade': p.escolaridade,
            'ano_escola': p.ano_escola,
            'modelo_kit_escolhido': p.modelo_kit_escolhido,
            'status_validacao': p.status_validacao,
        }
        for p in pendencias
    ]


def _registrar_tentativa_balcao_ia(cracha: int, nome_filho: str, mensagem: str) -> int:
    slug = (padroniza_texto(nome_filho) or 'DEP')[:60]
    registro = TentativaValidacaoIA.query.filter_by(
        cracha=int(cracha),
        fluxo='CRECHE_BALCAO',
        nome_slug=slug,
    ).first()

    if registro is None:
        registro = TentativaValidacaoIA(
            cracha=int(cracha),
            fluxo='CRECHE_BALCAO',
            nome_slug=slug,
            ultima_mensagem=mensagem,
            tentativas=1,
        )
        db.session.add(registro)
        db.session.commit()
        return 1

    if registro.ultima_mensagem == mensagem:
        registro.tentativas = int(registro.tentativas or 0) + 1
    else:
        registro.ultima_mensagem = mensagem
        registro.tentativas = 1
    db.session.commit()
    return int(registro.tentativas)


def _limpar_tentativa_balcao_ia(cracha: int, nome_filho: str) -> None:
    slug = (padroniza_texto(nome_filho) or 'DEP')[:60]
    TentativaValidacaoIA.query.filter_by(
        cracha=int(cracha),
        fluxo='CRECHE_BALCAO',
        nome_slug=slug,
    ).delete(synchronize_session=False)

def _verificar_colaborador_desligado(id_colaborador: int, status_retirada: str = '') -> dict:
    if str(status_retirada or '').upper() == 'CANCELADO_DESLIGADO':
        colab = db.session.get(Colaborador, int(id_colaborador))
        return {
            'desligado': True,
            'motivo': (colab.descricao_situacao if colab and colab.descricao_situacao else 'DESLIGADO').upper(),
            'data_demissao': colab.data_demissao.strftime('%d/%m/%Y') if (colab and colab.data_demissao) else None,
        }

    colab = db.session.get(Colaborador, int(id_colaborador))
    if not colab:
        return {'desligado': False, 'motivo': None, 'data_demissao': None}

    sit = str(colab.descricao_situacao or '').strip().upper()
    eh_desligado = sit in ('DESLIGADO', 'APOSENTADORIA P/INVALIDEZ') or colab.data_demissao is not None
    if not eh_desligado:
        return {'desligado': False, 'motivo': None, 'data_demissao': None}

    return {
        'desligado': True,
        'motivo': sit or 'DESLIGADO',
        'data_demissao': colab.data_demissao.strftime('%d/%m/%Y') if colab.data_demissao else None,
    }

@api_bp.route('/buscar/<string:termo_busca>', methods=['GET'])
def buscar_retirada(termo_busca):
    termo = str(termo_busca).strip()
    if 'RETIRADA_KIT:' in termo:
        termo = termo.replace('RETIRADA_KIT:', '').strip()

    apenas_numeros = "".join(filter(str.isdigit, termo))

    reg_dep = RetiradaDependente.query.filter_by(codigo_retirada=termo).first()
    reg_jovem = None
    if not reg_dep:
        reg_jovem = RetiradaJovemAprendiz.query.filter_by(codigo_retirada=termo).first()

    if not reg_dep and not reg_jovem and apenas_numeros.isdigit():
        id_num = int(apenas_numeros)
        reg_dep = RetiradaDependente.query.filter_by(id_colaborador=id_num).first()
        if not reg_dep:
            reg_jovem = RetiradaJovemAprendiz.query.filter_by(id_colaborador=id_num).first()

    if not reg_dep and not reg_jovem:
        termo_like = f"%{termo}%"
        reg_dep = RetiradaDependente.query.filter(
            or_(
                RetiradaDependente.nome_colaborador.ilike(termo_like),
                RetiradaDependente.resumo_kits.ilike(termo_like)
            )
        ).first()

        if not reg_dep:
            reg_jovem = RetiradaJovemAprendiz.query.filter(
                RetiradaJovemAprendiz.resumo_kits.ilike(termo_like)
            ).first()

    if reg_dep:
        sincronizar_detalhes_com_historico(reg_dep)
        dados = reg_dep.to_dict()
        dados['pendencias_matricula_creche'] = _buscar_pendencias_creche_balcao(
            reg_dep.id_colaborador,
            reg_dep.id_edital,
        )
        info_deslig = _verificar_colaborador_desligado(reg_dep.id_colaborador, reg_dep.status)
        dados['colaborador_desligado'] = info_deslig['desligado']
        dados['motivo_desligamento'] = info_deslig['motivo']
        dados['data_demissao'] = info_deslig['data_demissao']
        return jsonify({'sucesso': True, 'dados': dados}), 200

    if reg_jovem:
        sincronizar_detalhes_com_historico(reg_jovem)
        dados = reg_jovem.to_dict()
        dados['pendencias_matricula_creche'] = []
        info_deslig = _verificar_colaborador_desligado(reg_jovem.id_colaborador, reg_jovem.status)
        dados['colaborador_desligado'] = info_deslig['desligado']
        dados['motivo_desligamento'] = info_deslig['motivo']
        dados['data_demissao'] = info_deslig['data_demissao']
        return jsonify({'sucesso': True, 'dados': dados}), 200

    return jsonify({'sucesso': False, 'mensagem': 'Nenhum registro encontrado para este termo.'}), 404



@api_bp.route('/balcao/creche/validar-matricula', methods=['POST'])
def validar_matricula_creche_balcao():
    if not session.get('usuario_id'):
        return jsonify({'sucesso': False, 'mensagem': 'Usuário não autenticado.'}), 401

    id_inscricao_raw = str(request.form.get('id_inscricao', '')).strip()
    solicitar_revisao_rh = str(request.form.get('solicitar_revisao_rh', '')).lower() in ('1', 'true', 'sim')
    chave_s3_existente = str(request.form.get('chave_s3', '')).strip()

    if not id_inscricao_raw.isdigit():
        return jsonify({'sucesso': False, 'mensagem': 'ID da inscrição inválido.'}), 400

    id_inscricao = int(id_inscricao_raw)
    insc = InscricaoDependente.query.filter_by(
        id_inscricao=id_inscricao,
        condicao_especial='CRECHE_SEM_MATRICULA',
    ).first()

    if not insc:
        return jsonify({'sucesso': False, 'mensagem': 'Inscrição condicional (D1) não encontrada.'}), 404

    if not insc.exige_comprovante_balcao:
        return jsonify({
            'sucesso': True,
            'id_inscricao': id_inscricao,
            'mensagem': f'Comprovante de matrícula de {insc.nome_filho} já estava validado e liberado.',
        }), 200

    nome_operador = session.get('usuario_nome', 'Operador Desconhecido')

    if solicitar_revisao_rh:
        try:
            with transacao_dtl('creche_balcao_bypass_rh') as sessao:
                insc_lock = sessao.query(InscricaoDependente).filter_by(
                    id_inscricao=id_inscricao
                ).with_for_update().first()
                if not insc_lock:
                    return jsonify({'sucesso': False, 'mensagem': 'Inscrição não encontrada.'}), 404

                if chave_s3_existente:
                    insc_lock.url_comprovante_balcao_s3 = chave_s3_existente
                    docs_atuais = list(insc_lock.urls_documentos_s3 or [])
                    if not any(isinstance(d, dict) and d.get('chave_s3') == chave_s3_existente for d in docs_atuais):
                        docs_atuais.append({
                            'tipo': 'declaracao_escolar',
                            'chave_s3': chave_s3_existente,
                            'nome': 'matricula_balcao_rh',
                        })
                        insc_lock.urls_documentos_s3 = docs_atuais

                insc_lock.status_validacao = 'PENDENTE_RH'
                insc_lock.motivo_ia = (
                    f'{insc_lock.motivo_ia} | ' if insc_lock.motivo_ia else ''
                ) + f'Encaminhado do balcão para análise do RH por {nome_operador}.'

                sessao.add(LogAuditoriaInscricao(
                    id_edital=insc_lock.id_edital,
                    cracha=insc_lock.id_colaborador,
                    acao='CRECHE_BALCAO_BYPASS_RH',
                    detalhes=f'Dependente {insc_lock.nome_filho} encaminhado ao RH pelo balcão ({nome_operador}).',
                ))

            _limpar_tentativa_balcao_ia(insc.id_colaborador, insc.nome_filho)
            return jsonify({
                'sucesso': True,
                'requer_revisao_rh': True,
                'id_inscricao': id_inscricao,
                'mensagem': f'Documento de {insc.nome_filho} encaminhado para análise manual do RH. A baixa permanece bloqueada até aprovação.',
            }), 200
        except Exception as exc:
            return jsonify({'sucesso': False, 'mensagem': f'Erro ao encaminhar para o RH: {exc}'}), 500

    if 'arquivo' not in request.files:
        return jsonify({'sucesso': False, 'mensagem': 'Tire uma foto ou selecione o arquivo do comprovante de matrícula.'}), 400

    arquivo = request.files['arquivo']
    ok_arq, erro_arq = validar_arquivo_upload(arquivo)
    if not ok_arq:
        return jsonify({'sucesso': False, 'mensagem': erro_arq}), 400

    file_bytes = arquivo.read()
    nome_original = arquivo.filename or 'matricula_balcao.jpg'
    mime_type = arquivo.mimetype or 'application/octet-stream'

    chave_s3 = upload_documento_privado(
        file_bytes=file_bytes,
        nome_original=nome_original,
        mime_type=mime_type,
        codigo_edital=insc.campanha,
        cracha=insc.id_colaborador,
        tipo_doc='matricula_creche_balcao',
    )
    if not chave_s3:
        return jsonify({'sucesso': False, 'mensagem': 'Falha ao salvar a foto do comprovante. Tente novamente.'}), 500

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
            'chave_s3': chave_s3,
            'mensagem': 'Instabilidade temporária ao analisar a foto com a IA. Tente novamente em instantes.',
        }), 503

    if err_ia:
        return jsonify({
            'sucesso': False,
            'erro_tecnico': True,
            'chave_s3': chave_s3,
            'mensagem': err_ia,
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
            'chave_s3': chave_s3,
            'mensagem': 'Instabilidade temporária ao conferir os dados do documento. Tente novamente em instantes.',
        }), 503

    if not valido:
        tentativas = _registrar_tentativa_balcao_ia(
            insc.id_colaborador,
            insc.nome_filho,
            msg_validacao or 'Documento não validado pela IA.',
        )
        return jsonify({
            'sucesso': False,
            'chave_s3': chave_s3,
            'tentativas': tentativas,
            'liberar_revisao_rh': tentativas >= 2,
            'nome_dependente_cadastrado': insc.nome_filho,
            'mensagem': msg_validacao or f'O comprovante enviado não corresponde à dependente {insc.nome_filho}.',
        }), 422

    try:
        with transacao_dtl('creche_balcao_validar_matricula') as sessao:
            insc_lock = sessao.query(InscricaoDependente).filter_by(
                id_inscricao=id_inscricao
            ).with_for_update().first()
            if not insc_lock:
                return jsonify({'sucesso': False, 'mensagem': 'Inscrição não encontrada.'}), 404

            insc_lock.exige_comprovante_balcao = False
            insc_lock.url_comprovante_balcao_s3 = chave_s3
            insc_lock.comprovante_conferido_por = nome_operador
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
                cracha=insc_lock.id_colaborador,
                acao='CRECHE_MATRICULA_BALCAO_IA',
                detalhes=f'Dependente {insc_lock.nome_filho} liberada no balcão após validação IA ({nome_operador}).',
            ))
        _limpar_tentativa_balcao_ia(insc.id_colaborador, insc.nome_filho)
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao liberar baixa: {exc}'}), 500

    return jsonify({
        'sucesso': True,
        'id_inscricao': id_inscricao,
        'chave_s3': chave_s3,
        'mensagem': f'Documento conferido! O comprovante corresponde à dependente {insc.nome_filho}. Baixa liberada.',
    }), 200


@api_bp.route('/dar-baixa-item', methods=['POST'])
def dar_baixa_item():
    data = request.json or {}
    codigo_str = data.get('codigo_retirada', '').strip()
    index_kit = data.get('index_kit')
    modelo_baixa = data.get('modelo_baixa', '---').strip()
    nome_dependente = data.get('nome_dependente', '').strip()

    if 'RETIRADA_KIT:' in codigo_str:
        codigo_str = codigo_str.replace('RETIRADA_KIT:', '').strip()

    if not codigo_str or index_kit is None:
        return jsonify({'sucesso': False, 'mensagem': 'Dados incompletos para baixa.'}), 400

    if modelo_baixa == '---' or not modelo_baixa:
        return jsonify({'sucesso': False, 'mensagem': 'Selecione um modelo de kit válido antes de confirmar a entrega.'}), 400

    chave_idempotencia = request.headers.get('X-Idempotency-Key')
    acao_idemp, resp_idemp, status_idemp = iniciar_chave_idempotencia(
        chave=chave_idempotencia,
        endpoint='/api/dar-baixa-item',
        payload={
            'codigo_retirada': codigo_str,
            'index_kit': index_kit,
            'modelo_baixa': modelo_baixa,
            'nome_dependente': nome_dependente,
        },
        cracha=None,
    )

    if acao_idemp == 'REPLAY':
        return jsonify(resp_idemp), status_idemp or 200
    if acao_idemp in ('EM_ANDAMENTO', 'CONFLITO_PAYLOAD'):
        return jsonify(resp_idemp), status_idemp or 409

    def _executar_baixa():
        reg = (
            RetiradaDependente.query
            .filter_by(codigo_retirada=codigo_str)
            .with_for_update()
            .first()
        )
        tipo_pub = 'Dependente'
        if not reg:
            reg = (
                RetiradaJovemAprendiz.query
                .filter_by(codigo_retirada=codigo_str)
                .with_for_update()
                .first()
            )
            tipo_pub = 'Jovem Aprendiz'

        if not reg:
            db.session.rollback()
            return {'sucesso': False, 'mensagem': 'Registro de retirada não encontrado.'}, 404

        chave_item = f"kit_{index_kit}"
        detalhes = dict(reg.detalhes_entregas or {})
        if detalhes.get(chave_item, {}).get('entregue') is True:
            db.session.rollback()
            return {
                'sucesso': False,
                'mensagem': f'Atenção! Este kit ({index_kit + 1}) já consta como ENTREGUE no sistema.',
            }, 409

        info_deslig = _verificar_colaborador_desligado(reg.id_colaborador, reg.status)
        if info_deslig['desligado']:
            db.session.rollback()
            data_txt = f" (Demissão: {info_deslig['data_demissao']})" if info_deslig['data_demissao'] else ''
            return {
                'sucesso': False,
                'colaborador_desligado': True,
                'mensagem': (
                    f"Baixa bloqueada! COLABORADOR DESLIGADO — {info_deslig['motivo']}{data_txt}. "
                    "As bolsas deste colaborador não podem ser entregues."
                ),
            }, 409

        if tipo_pub == 'Dependente':
            pendencias_creche = (
                InscricaoDependente.query
                .filter(
                    InscricaoDependente.id_colaborador == reg.id_colaborador,
                    InscricaoDependente.condicao_especial == 'CRECHE_SEM_MATRICULA',
                    InscricaoDependente.exige_comprovante_balcao.is_(True),
                    InscricaoDependente.status_validacao.notin_(['REPROVADO_RH', 'RECICLADO_DESLIGADO']),
                )
                .all()
            )
            nome_dep_norm = padroniza_texto(nome_dependente)
            pendencia_bloqueante = None
            for p in pendencias_creche:
                if not nome_dep_norm or padroniza_texto(p.nome_filho) == nome_dep_norm:
                    pendencia_bloqueante = p
                    break

            if pendencia_bloqueante is not None:
                db.session.rollback()
                return {
                    'sucesso': False,
                    'exige_comprovante_balcao': True,
                    'id_inscricao': pendencia_bloqueante.id_inscricao,
                    'nome_filho': pendencia_bloqueante.nome_filho,
                    'mensagem': (
                        f'Baixa bloqueada! A dependente {pendencia_bloqueante.nome_filho} '
                        'exige envio e validação do Comprovante de Matrícula antes da entrega.'
                    ),
                }, 409

        item_est = (
            EstoqueKit.query
            .filter_by(codigo_kit=modelo_baixa, ativo=True)
            .with_for_update()
            .first()
        )

        if not item_est:
            db.session.rollback()
            return {
                'sucesso': False,
                'mensagem': f'O modelo "{modelo_baixa}" ainda não possui entrada cadastrada no estoque!',
            }, 400

        lote_total = item_est.quantidade_disponivel or 0
        saidas = item_est.quantidade_baixada or 0
        saldo_balcao = max(0, lote_total - saidas)

        resumo_beneficiario = str(getattr(reg, 'resumo_kits', '') or "")
        is_orfeo = any(term in resumo_beneficiario.upper() for term in ["ÓRFÃOS", "ORFAOS", "AUTOMÁTICOS", "AUTOMATICOS"])

        modelo_esperado = "---"
        if not is_orfeo:
            partes = resumo_beneficiario.split('|')
            texto_item = partes[index_kit] if index_kit < len(partes) else resumo_beneficiario
            for m in MODELOS_OFICIAIS:
                if re.search(r'\b' + re.escape(m) + r'\b', texto_item, re.IGNORECASE):
                    modelo_esperado = m
                    break
            if modelo_esperado == "---":
                for m in MODELOS_OFICIAIS:
                    if re.search(r'\b' + re.escape(m) + r'\b', resumo_beneficiario, re.IGNORECASE):
                        modelo_esperado = m
                        break

        if not is_orfeo and modelo_esperado.lower() == modelo_baixa.lower():
            if saldo_balcao <= 0:
                db.session.rollback()
                return {
                    'sucesso': False,
                    'mensagem': f'Atenção! Não há mochilas do modelo "{modelo_baixa}" em estoque no balcão (Saldo: 0 un).',
                }, 409
        else:
            reserva = item_est.quantidade_reservada or 0
            sobra_atual = saldo_balcao - reserva
            if sobra_atual <= 0:
                db.session.rollback()
                return {
                    'sucesso': False,
                    'mensagem': f'Atenção! O modelo "{modelo_baixa}" está ESGOTADO para escolha presencial (Sobra: 0 un).',
                }, 409

        detalhes[chave_item] = {
            'entregue': True,
            'modelo': modelo_baixa,
            'nome_dependente': nome_dependente,
            'data_entrega': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        total_kits = reg.qtd_kits
        qtd_entregues = sum(1 for v in detalhes.values() if isinstance(v, dict) and v.get('entregue') is True)

        if qtd_entregues >= total_kits:
            reg.status = 'ENTREGUE'
        elif qtd_entregues > 0:
            reg.status = 'ENTREGA PARCIAL'
        else:
            reg.status = 'PENDENTE'

        reg.detalhes_entregas = detalhes
        reg.data_entrega = datetime.now()

        tem_divergencia = (modelo_esperado != "---" and modelo_esperado.lower() != modelo_baixa.lower() and not is_orfeo)

        nome_op = session.get('usuario_nome', 'Operador Desconhecido')
        id_user = session.get('usuario_id')
        nome_titular = getattr(reg, 'nome_colaborador', None) or (reg.extrair_nome_jovem() if hasattr(reg, 'extrair_nome_jovem') else 'Beneficiário')

        nome_completo_registro = nome_titular
        if nome_dependente and nome_dependente != nome_titular:
            nome_completo_registro = f"{nome_titular} — Filho: {nome_dependente}"

        log_baixa = HistoricoBaixa(
            id_usuario=id_user,
            nome_operador=nome_op,
            codigo_retirada=reg.codigo_retirada,
            id_colaborador=reg.id_colaborador,
            nome_beneficiario=nome_completo_registro,
            tipo_publico=tipo_pub,
            index_kit=index_kit,
            modelo_baixa=modelo_baixa,
            divergencia_modelo=tem_divergencia,
            modelo_esperado=modelo_esperado if tem_divergencia else None,
        )
        db.session.add(log_baixa)

        item_est.quantidade_baixada = (item_est.quantidade_baixada or 0) + 1

        mov = MovimentacaoEstoque(
            id_estoque=item_est.id_estoque,
            tipo_movimentacao='SAIDA_BAIXA',
            quantidade=1,
            codigo_retirada=reg.codigo_retirada,
            observacao=f"Baixa presencial ({tipo_pub}) - Beneficiário: {nome_completo_registro}",
        )
        db.session.add(mov)

        if not is_orfeo and modelo_esperado != "---":
            if modelo_esperado.lower() == modelo_baixa.lower():
                item_est.quantidade_reservada = max(0, (item_est.quantidade_reservada or 0) - 1)
            else:
                item_esperado = (
                    EstoqueKit.query
                    .filter_by(codigo_kit=modelo_esperado)
                    .with_for_update()
                    .first()
                )
                if item_esperado:
                    item_esperado.quantidade_reservada = max(0, (item_esperado.quantidade_reservada or 0) - 1)

        db.session.commit()

        return {
            'sucesso': True,
            'mensagem': f'Kit {index_kit + 1} baixado com sucesso! (Modelo: {modelo_baixa})',
            'dados': reg.to_dict(),
        }, 200

    try:
        resposta, status_http = executar_com_retry_lock(_executar_baixa)
        if status_http == 200:
            concluir_chave_idempotencia(chave_idempotencia, status_http, resposta)
        else:
            falhar_chave_idempotencia(chave_idempotencia, status_http, resposta.get('mensagem'))
        return jsonify(resposta), status_http

    except OperationalError:
        msg = 'O sistema está ocupado processando este item no balcão. Por favor, tente novamente em instantes.'
        falhar_chave_idempotencia(chave_idempotencia, 503, msg)
        return jsonify({'sucesso': False, 'mensagem': msg}), 503

    except SQLAlchemyError:
        msg = 'Ocorreu uma inconsistência no banco de dados. A operação foi cancelada com segurança.'
        falhar_chave_idempotencia(chave_idempotencia, 500, msg)
        return jsonify({'sucesso': False, 'mensagem': msg}), 500


@api_bp.route('/historico-baixas', methods=['GET'])
def listar_historico():
    id_user = session.get('usuario_id')
    perfil_user = session.get('usuario_perfil')

    if not id_user:
        return jsonify({'sucesso': False, 'mensagem': 'Usuário não autenticado.'}), 401

    user_target_id = request.args.get('id_usuario', type=int)

    if perfil_user != 'ADMIN':
        user_target_id = id_user

    query = db.session.query(
        HistoricoBaixa.id_historico,
        HistoricoBaixa.data_baixa,
        HistoricoBaixa.nome_operador,
        HistoricoBaixa.nome_beneficiario,
        HistoricoBaixa.id_colaborador,
        HistoricoBaixa.tipo_publico,
        HistoricoBaixa.modelo_baixa,
        HistoricoBaixa.divergencia_modelo,
        HistoricoBaixa.modelo_esperado
    )

    if user_target_id:
        query = query.filter(HistoricoBaixa.id_usuario == user_target_id)

    historicos = query.order_by(HistoricoBaixa.data_baixa.desc()).limit(200).all()

    lista_formatada = []
    for h in historicos:
        dt_str = ""
        if h.data_baixa:
            data_brasilia = h.data_baixa - timedelta(hours=3)
            dt_str = data_brasilia.strftime("%d/%m/%Y %H:%M:%S")

        lista_formatada.append({
            'id_historico': h.id_historico,
            'data_baixa': dt_str,
            'nome_operador': h.nome_operador,
            'nome_beneficiario': h.nome_beneficiario,
            'id_colaborador': h.id_colaborador,
            'tipo_publico': h.tipo_publico,
            'modelo_baixa': h.modelo_baixa,
            'divergencia_modelo': getattr(h, 'divergencia_modelo', False),
            'modelo_esperado': getattr(h, 'modelo_esperado', '---')
        })

    return jsonify({
        'sucesso': True,
        'perfil_logado': perfil_user,
        'historico': lista_formatada
    }), 200


@api_bp.route('/estoque/movimentacoes', methods=['GET'])
def listar_movimentacoes_estoque():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    movs = db.session.query(
        MovimentacaoEstoque.data_movimentacao,
        EstoqueKit.codigo_kit,
        MovimentacaoEstoque.tipo_movimentacao,
        MovimentacaoEstoque.quantidade,
        MovimentacaoEstoque.observacao
    ).join(
        EstoqueKit, MovimentacaoEstoque.id_estoque == EstoqueKit.id_estoque
    ).order_by(
        MovimentacaoEstoque.data_movimentacao.desc()
    ).limit(300).all()

    lista = []
    for m in movs:
        dt_str = ""
        if m.data_movimentacao:
            data_brasilia = m.data_movimentacao - timedelta(hours=3)
            dt_str = data_brasilia.strftime("%d/%m/%Y %H:%M:%S")

        lista.append({
            'data_movimentacao': dt_str,
            'codigo_kit': m.codigo_kit,
            'tipo_movimentacao': m.tipo_movimentacao,
            'quantidade': m.quantidade,
            'observacao': m.observacao or '---'
        })

    return jsonify({'sucesso': True, 'movimentacoes': lista}), 200


@api_bp.route('/editar-baixa-historico', methods=['PUT'])
def editar_baixa_historico():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado. Apenas administradores podem alterar baixas.'}), 403

    data = request.json or {}
    id_historico = data.get('id_historico')
    novo_modelo = data.get('novo_modelo', '').strip()

    if not id_historico or not novo_modelo:
        return jsonify({'sucesso': False, 'mensagem': 'Dados incompletos.'}), 400

    log_baixa = HistoricoBaixa.query.get(id_historico)
    if not log_baixa:
        return jsonify({'sucesso': False, 'mensagem': 'Registro de histórico não encontrado.'}), 404

    reg = RetiradaDependente.query.filter_by(codigo_retirada=log_baixa.codigo_retirada).first()
    if not reg:
        reg = RetiradaJovemAprendiz.query.filter_by(codigo_retirada=log_baixa.codigo_retirada).first()

    modelo_antigo = log_baixa.modelo_baixa

    # Valida se o modelo já está alinhado tanto no histórico quanto no JSON do cartão
    detalhes_atuais = reg.detalhes_entregas or {} if reg else {}
    chave_item = f"kit_{log_baixa.index_kit}"
    modelo_no_cartao = detalhes_atuais.get(chave_item, {}).get('modelo')

    if modelo_antigo == novo_modelo and modelo_no_cartao == novo_modelo:
        return jsonify({'sucesso': True, 'mensagem': 'O modelo selecionado é idêntico ao atual.'}), 200

    # 1. Validação de estoque para o novo modelo
    item_novo = EstoqueKit.query.filter_by(codigo_kit=novo_modelo, ativo=True).first()
    if not item_novo:
        return jsonify({'sucesso': False, 'mensagem': f'O modelo "{novo_modelo}" não possui cadastro ativo no estoque.'}), 400

    lote_total = item_novo.quantidade_disponivel or 0
    saidas = item_novo.quantidade_baixada or 0
    saldo_balcao = max(0, lote_total - saidas)

    if modelo_antigo != novo_modelo and saldo_balcao <= 0:
        return jsonify({'sucesso': False, 'mensagem': f'Atenção! O modelo "{novo_modelo}" está esgotado no balcão (Saldo: 0 un).'}), 400

    # 2. Identificação do usuário e perfil da sessão ativa
    nome_admin = session.get('usuario_nome', 'Administrador')
    perfil_admin = session.get('usuario_perfil', 'ADMIN')

    # 3. Atualização forçada do JSON em retiradas
    if reg:
        detalhes = copy.deepcopy(dict(reg.detalhes_entregas or {}))
        if chave_item in detalhes and isinstance(detalhes[chave_item], dict):
            detalhes[chave_item]['modelo'] = novo_modelo
            detalhes[chave_item]['entregue'] = True
            reg.detalhes_entregas = detalhes
            flag_modified(reg, 'detalhes_entregas')

        resumo_texto = str(getattr(reg, 'resumo_kits', '') or "")
        modelo_esperado = "---"
        for m in MODELOS_OFICIAIS:
            if re.search(r'\b' + re.escape(m) + r'\b', resumo_texto, re.IGNORECASE):
                modelo_esperado = m
                break

        log_baixa.modelo_baixa = novo_modelo
        if modelo_esperado != "---" and modelo_esperado.lower() != novo_modelo.lower():
            log_baixa.divergencia_modelo = True
            log_baixa.modelo_esperado = modelo_esperado
        else:
            log_baixa.divergencia_modelo = False
            log_baixa.modelo_esperado = None

    # 4. Estorno e nova dedução auditada no estoque
    if modelo_antigo != novo_modelo:
        item_antigo = EstoqueKit.query.filter_by(codigo_kit=modelo_antigo).first()
        if item_antigo:
            item_antigo.quantidade_baixada = max(0, (item_antigo.quantidade_baixada or 0) - 1)
            mov_estorno = MovimentacaoEstoque(
                id_estoque=item_antigo.id_estoque,
                tipo_movimentacao='ESTORNO_CORRECAO',
                quantidade=1,
                codigo_retirada=log_baixa.codigo_retirada,
                observacao=f"Estorno por correção de histórico ({perfil_admin}: {nome_admin})"
            )
            db.session.add(mov_estorno)

        item_novo.quantidade_baixada = (item_novo.quantidade_baixada or 0) + 1
        mov_saida = MovimentacaoEstoque(
            id_estoque=item_novo.id_estoque,
            tipo_movimentacao='SAIDA_CORRECAO',
            quantidade=1,
            codigo_retirada=log_baixa.codigo_retirada,
            observacao=f"Saída por alteração de kit no histórico de {modelo_antigo} para {novo_modelo} ({perfil_admin}: {nome_admin})"
        )
        db.session.add(mov_saida)

    db.session.commit()
    recalibrar_estoque()

    return jsonify({
        'sucesso': True,
        'mensagem': f'Modelo alterado com sucesso para "{novo_modelo}"!'
    }), 200

@api_bp.route('/revogar-baixa-historico', methods=['POST'])
def revogar_baixa_historico():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado. Apenas administradores podem revogar baixas.'}), 403

    data = request.json or {}
    id_historico = data.get('id_historico')

    if not id_historico:
        return jsonify({'sucesso': False, 'mensagem': 'ID do histórico não informado.'}), 400

    log_baixa = HistoricoBaixa.query.get(id_historico)
    if not log_baixa:
        return jsonify({'sucesso': False, 'mensagem': 'Registro de histórico não encontrado.'}), 404

    modelo_estornado = log_baixa.modelo_baixa
    codigo_retirada = log_baixa.codigo_retirada
    index_kit_revogado = log_baixa.index_kit

    reg = RetiradaDependente.query.filter_by(codigo_retirada=codigo_retirada).first()
    if not reg:
        reg = RetiradaJovemAprendiz.query.filter_by(codigo_retirada=codigo_retirada).first()

    if not reg:
        return jsonify({'sucesso': False, 'mensagem': 'Registro de retirada correspondente não foi encontrado.'}), 404

    detalhes = dict(reg.detalhes_entregas or {})
    chave_item = f"kit_{index_kit_revogado}"

    if chave_item in detalhes:
        detalhes[chave_item] = {
            'entregue': False,
            'modelo': '---',
            'data_entrega': None
        }
        reg.detalhes_entregas = detalhes

    qtd_entregues_restantes = sum(
        1 for v in detalhes.values() 
        if isinstance(v, dict) and v.get('entregue') is True
    )

    if qtd_entregues_restantes == 0:
        reg.status = 'PENDENTE'
        reg.data_entrega = None
    else:
        reg.status = 'ENTREGA PARCIAL'

    item_estoque = EstoqueKit.query.filter_by(codigo_kit=modelo_estornado).first()
    if item_estoque:
        item_estoque.quantidade_baixada = max(0, (item_estoque.quantidade_baixada or 0) - 1)
        
        mov_estorno = MovimentacaoEstoque(
            id_estoque=item_estoque.id_estoque,
            tipo_movimentacao='REVOGACAO_ADMIN',
            quantidade=1,
            codigo_retirada=codigo_retirada,
            observacao=f"Revogação de baixa efetuada pelo Admin ({session.get('usuario_nome')}) - Modelo {modelo_estornado}"
        )
        db.session.add(mov_estorno)

    db.session.delete(log_baixa)
    db.session.commit()
    recalibrar_estoque()

    return jsonify({
        'sucesso': True,
        'mensagem': f'Baixa revogada com sucesso! O modelo "{modelo_estornado}" foi devolvido ao estoque e o status foi atualizado para {reg.status}.'
    }), 200


@api_bp.route('/historico-ranking-operadores', methods=['GET'])
def ranking_operadores():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    resultados = db.session.query(
        Usuario.id_usuario,
        Usuario.nome,
        Usuario.email,
        Usuario.perfil,
        func.coalesce(func.count(HistoricoBaixa.id_historico), 0).label('total_baixas'),
        func.max(HistoricoBaixa.data_baixa).label('ultima_baixa')
    ).outerjoin(
        HistoricoBaixa, Usuario.id_usuario == HistoricoBaixa.id_usuario
    ).group_by(
        Usuario.id_usuario, Usuario.nome, Usuario.email, Usuario.perfil
    ).order_by(
        func.count(HistoricoBaixa.id_historico).desc()
    ).all()

    ranking = []
    for r in resultados:
        ultima = None
        if r.ultima_baixa:
            dt_br = r.ultima_baixa - timedelta(hours=3)
            ultima = dt_br.strftime("%d/%m/%Y %H:%M:%S")

        ranking.append({
            'id_usuario': r.id_usuario,
            'nome': r.nome,
            'email': r.email,
            'perfil': r.perfil,
            'total_baixas': r.total_baixas,
            'ultima_baixa': ultima or "Nenhuma baixa"
        })

    return jsonify({
        'sucesso': True,
        'ranking': ranking
    }), 200


@api_bp.route('/usuarios', methods=['GET'])
def listar_usuarios():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    users = db.session.query(
        Usuario.id_usuario,
        Usuario.nome,
        Usuario.email,
        Usuario.perfil,
        Usuario.ativo
    ).order_by(Usuario.data_criacao.desc()).all()

    return jsonify({
        'sucesso': True,
        'usuarios': [
            {
                'id_usuario': u.id_usuario,
                'nome': u.nome,
                'email': u.email,
                'perfil': u.perfil,
                'ativo': u.ativo
            } for u in users
        ]
    }), 200


@api_bp.route('/usuarios/<int:id_usuario>', methods=['PUT'])
def atualizar_usuario(id_usuario):
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    user = Usuario.query.get(id_usuario)
    if not user:
        return jsonify({'sucesso': False, 'mensagem': 'Usuário não encontrado.'}), 404

    if user.email.lower() == 'admin@funfarme.com.br':
        return jsonify({'sucesso': False, 'mensagem': 'O usuário Administrador Master não pode ser alterado.'}), 400

    data = request.json or {}
    if 'nome' in data and data['nome'].strip():
        user.nome = data['nome'].strip()
    if 'email' in data and data['email'].strip():
        user.email = data['email'].strip().lower()
    if 'perfil' in data and data['perfil'].strip():
        user.perfil = data['perfil'].strip().upper()
    if 'senha' in data and data['senha'].strip():
        user.set_senha(data['senha'].strip())

    db.session.commit()
    return jsonify({'sucesso': True, 'mensagem': 'Usuário atualizado com sucesso!'}), 200


@api_bp.route('/usuarios/<int:id_usuario>', methods=['DELETE'])
def excluir_usuario(id_usuario):
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    user = Usuario.query.get(id_usuario)
    if not user:
        return jsonify({'sucesso': False, 'mensagem': 'Usuário não encontrado.'}), 404

    if user.email.lower() == 'admin@funfarme.com.br':
        return jsonify({'sucesso': False, 'mensagem': 'O usuário Administrador Master não pode ser excluído.'}), 400

    if session.get('usuario_id') == id_usuario:
        return jsonify({'sucesso': False, 'mensagem': 'Você não pode excluir sua própria conta.'}), 400

    db.session.delete(user)
    db.session.commit()
    return jsonify({'sucesso': True, 'mensagem': 'Usuário excluído com sucesso!'}), 200


@api_bp.route('/estoque/listar', methods=['GET'])
def listar_estoque():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    info_calibragem = recalibrar_estoque()
    itens = EstoqueKit.query.order_by(EstoqueKit.codigo_kit.asc()).all()
    
    return jsonify({
        'sucesso': True,
        'estoque': [item.to_dict() for item in itens],
        'calibragem': info_calibragem
    }), 200

@api_bp.route('/estoque/alternar-status', methods=['PUT'])
def alternar_status_estoque():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado. Apenas administradores podem alterar o status.'}), 403

    data = request.json or {}
    codigo_kit = data.get('codigo_kit', '').strip()

    if not codigo_kit:
        return jsonify({'sucesso': False, 'mensagem': 'Modelo do kit não informado.'}), 400

    item = EstoqueKit.query.filter_by(codigo_kit=codigo_kit).first()
    if not item:
        return jsonify({'sucesso': False, 'mensagem': 'Modelo não encontrado no estoque.'}), 404

    item.ativo = not item.ativo
    novo_status_str = "ativado" if item.ativo else "inativado"

    mov = MovimentacaoEstoque(
        id_estoque=item.id_estoque,
        tipo_movimentacao='ALTERACAO_STATUS',
        quantidade=0,
        observacao=f"Modelo {novo_status_str} pelo Admin {session.get('usuario_nome')}"
    )
    db.session.add(mov)
    db.session.commit()

    return jsonify({
        'sucesso': True,
        'mensagem': f'O modelo "{codigo_kit}" foi {novo_status_str} com sucesso!',
        'novo_status': item.ativo
    }), 200

@api_bp.route('/estoque/inativar', methods=['PUT'])
def inativar_estoque():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado. Apenas administradores podem inativar modelos.'}), 403

    data = request.json or {}
    codigo_kit = data.get('codigo_kit', '').strip()

    if not codigo_kit:
        return jsonify({'sucesso': False, 'mensagem': 'Modelo do kit não informado.'}), 400

    item = EstoqueKit.query.filter_by(codigo_kit=codigo_kit).first()
    if not item:
        return jsonify({'sucesso': False, 'mensagem': 'Modelo não encontrado no estoque.'}), 404

    item.ativo = False

    mov = MovimentacaoEstoque(
        id_estoque=item.id_estoque,
        tipo_movimentacao='INATIVACAO',
        quantidade=0,
        observacao=f"Modelo inativado pelo Admin {session.get('usuario_nome')}"
    )
    db.session.add(mov)
    db.session.commit()

    return jsonify({'sucesso': True, 'mensagem': f'O modelo "{codigo_kit}" foi inativado e bloqueado para novas baixas!'}), 200

@api_bp.route('/estoque/entrada', methods=['POST'])
def entrada_estoque():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    data = request.json or {}
    codigo_kit = data.get('codigo_kit', '').strip()
    quantidade = data.get('quantidade', 0)
    observacao = data.get('observacao', 'Entrada manual de lote')

    if not codigo_kit or quantidade <= 0:
        return jsonify({'sucesso': False, 'mensagem': 'Informe o modelo e uma quantidade válida.'}), 400

    item = EstoqueKit.query.filter_by(codigo_kit=codigo_kit).first()
    if not item:
        item = EstoqueKit(
            codigo_kit=codigo_kit,
            descricao_kit=f"Kit Escolar {codigo_kit}",
            quantidade_disponivel=quantidade,
            quantidade_reservada=0,
            quantidade_baixada=0
        )
        db.session.add(item)
    else:
        item.quantidade_disponivel += quantidade

    db.session.flush()

    mov = MovimentacaoEstoque(
        id_estoque=item.id_estoque,
        tipo_movimentacao='ENTRADA',
        quantidade=quantidade,
        observacao=f"{observacao} (Admin: {session.get('usuario_nome')})"
    )
    db.session.add(mov)
    db.session.commit()

    return jsonify({'sucesso': True, 'mensagem': f'{quantidade} unidades adicionadas ao modelo {codigo_kit}!'}), 200
@api_bp.route('/estoque/entrada-auto', methods=['POST'])
def entrada_automatica_estoque():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado. Apenas administradores podem dar entrada automática.'}), 403

    if 'arquivo' not in request.files:
        return jsonify({'sucesso': False, 'mensagem': 'Nenhum arquivo enviado.'}), 400

    arquivo = request.files['arquivo']
    if not arquivo or arquivo.filename == '':
        return jsonify({'sucesso': False, 'mensagem': 'Selecione um arquivo Excel válido.'}), 400

    extensao = arquivo.filename.rsplit('.', 1)[-1].lower()
    if extensao not in ['xlsx', 'xls']:
        return jsonify({'sucesso': False, 'mensagem': 'Formato inválido. Envie um arquivo Excel (.xlsx ou .xls).'}), 400

    try:
        df = pd.read_excel(arquivo)
        # Normaliza nomes de colunas (sem espaços e em minúsculo)
        df.columns = [str(c).strip().lower() for c in df.columns]

        col_nome = None
        col_qtd = None

        for c in df.columns:
            if c in ['nome', 'modelo', 'kit', 'mochila', 'modelo_kit']:
                col_nome = c
            elif c in ['quantidade', 'qtd', 'quant', 'total']:
                col_qtd = c

        if not col_nome or not col_qtd:
            return jsonify({
                'sucesso': False,
                'mensagem': 'A planilha deve conter obrigatoriamente as colunas "Nome" (ou Modelo) e "Quantidade".'
            }), 400

        total_adicionado = 0
        modelos_processados = 0
        linhas_ignoradas = 0

        for _, row in df.iterrows():
            nome_bruto = str(row[col_nome]).strip()
            if not nome_bruto or nome_bruto.lower() in ['nan', 'none', '---']:
                linhas_ignoradas += 1
                continue

            try:
                qtd = int(row[col_qtd])
            except (ValueError, TypeError):
                linhas_ignoradas += 1
                continue

            if qtd <= 0:
                linhas_ignoradas += 1
                continue

            # Localiza o modelo no banco sem distinção de maiúsculas/minúsculas
            item = EstoqueKit.query.filter(EstoqueKit.codigo_kit.ilike(nome_bruto)).first()
            if not item:
                # Se não existir, cadastra o novo modelo oficial
                item = EstoqueKit(
                    codigo_kit=nome_bruto,
                    descricao_kit=f"Kit Escolar {nome_bruto}",
                    quantidade_disponivel=qtd,
                    quantidade_reservada=0,
                    quantidade_baixada=0,
                    ativo=True
                )
                db.session.add(item)
                db.session.flush()
            else:
                item.quantidade_disponivel = (item.quantidade_disponivel or 0) + qtd

            # Registra auditoria da movimentação
            mov = MovimentacaoEstoque(
                id_estoque=item.id_estoque,
                tipo_movimentacao='ENTRADA_AUTO',
                quantidade=qtd,
                observacao=f"Entrada em lote via Excel ({arquivo.filename}) por {session.get('usuario_nome')}"
            )
            db.session.add(mov)

            total_adicionado += qtd
            modelos_processados += 1

        db.session.commit()
        recalibrar_estoque()

        return jsonify({
            'sucesso': True,
            'mensagem': f'Entrada automática concluída! {total_adicionado} unidades distribuídas em {modelos_processados} modelos.',
            'total_adicionado': total_adicionado,
            'modelos_processados': modelos_processados,
            'linhas_ignoradas': linhas_ignoradas
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao ler planilha: {str(e)}'}), 500

@api_bp.route('/estoque/ajustar', methods=['PUT'])
def ajustar_estoque():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    data = request.json or {}
    codigo_kit = data.get('codigo_kit', '').strip()
    nova_quantidade = data.get('quantidade')

    if not codigo_kit or nova_quantidade is None or nova_quantidade < 0:
        return jsonify({'sucesso': False, 'mensagem': 'Informações inválidas para ajuste.'}), 400

    item = EstoqueKit.query.filter_by(codigo_kit=codigo_kit).first()
    if not item:
        return jsonify({'sucesso': False, 'mensagem': 'Modelo não encontrado no estoque.'}), 404

    qtd_antiga = item.quantidade_disponivel
    item.quantidade_disponivel = nova_quantidade

    mov = MovimentacaoEstoque(
        id_estoque=item.id_estoque,
        tipo_movimentacao='AJUSTE_MANUAL',
        quantidade=nova_quantidade - qtd_antiga,
        observacao=f"Ajuste manual de {qtd_antiga} un para {nova_quantidade} un por {session.get('usuario_nome')}"
    )
    db.session.add(mov)
    db.session.commit()

    return jsonify({'sucesso': True, 'mensagem': f'Estoque do modelo {codigo_kit} redefinido para {nova_quantidade} unidades com sucesso!'}), 200


@api_bp.route('/estoque/disponibilidade', methods=['GET'])
def estoque_disponibilidade():
    estoques = EstoqueKit.query.filter_by(ativo=True).all()
    disponibilidade = {}

    for est in estoques:
        reserva = est.quantidade_reservada or 0
        saidas = getattr(est, 'quantidade_baixada', 0) or 0
        lote_total = est.quantidade_disponivel or 0
        saldo_balcao = max(0, lote_total - saidas)
        sobra = saldo_balcao - reserva

        disponibilidade[est.codigo_kit] = {
            'entrada_total': lote_total,
            'saidas_presenciais': saidas,
            'saldo_balcao': saldo_balcao,
            'reserva_garantida': reserva,
            'sobra_orfaos': max(0, sobra)
        }

    return jsonify({'sucesso': True, 'disponibilidade': disponibilidade}), 200


@api_bp.route('/estoque/detalhes/<string:modelo_kit>', methods=['GET'])
def estoque_detalhes_modelo(modelo_kit):
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    modelo_limpo = str(modelo_kit).strip()
    
    baixas = db.session.query(
        HistoricoBaixa.data_baixa,
        HistoricoBaixa.nome_operador,
        HistoricoBaixa.nome_beneficiario,
        HistoricoBaixa.id_colaborador,
        HistoricoBaixa.tipo_publico
    ).filter(
        HistoricoBaixa.modelo_baixa.ilike(modelo_limpo)
    ).order_by(
        HistoricoBaixa.data_baixa.desc()
    ).all()

    lista_estratificada = []
    for b in baixas:
        dt_str = ""
        if b.data_baixa:
            data_brasilia = b.data_baixa - timedelta(hours=3)
            dt_str = data_brasilia.strftime("%d/%m/%Y %H:%M:%S")

        lista_estratificada.append({
            'data_baixa': dt_str,
            'nome_operador': b.nome_operador or 'Sistema / Anônimo',
            'nome_beneficiario': b.nome_beneficiario or 'NÃO INFORMADO',
            'id_colaborador': b.id_colaborador,
            'tipo_publico': b.tipo_publico
        })

    return jsonify({
        'sucesso': True,
        'modelo': modelo_limpo,
        'total_baixado': len(lista_estratificada),
        'historico': lista_estratificada
    }), 200
@api_bp.route('/estoque/exportar-movimentacoes', methods=['GET'])
def exportar_todas_movimentacoes_csv():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    movs = db.session.query(
        MovimentacaoEstoque.data_movimentacao,
        EstoqueKit.codigo_kit,
        MovimentacaoEstoque.tipo_movimentacao,
        MovimentacaoEstoque.quantidade,
        MovimentacaoEstoque.observacao
    ).join(
        EstoqueKit, MovimentacaoEstoque.id_estoque == EstoqueKit.id_estoque
    ).order_by(
        MovimentacaoEstoque.data_movimentacao.desc()
    ).all()

    output = StringIO()
    writer = csv.writer(output, delimiter=';')
    writer.writerow(['Data/Hora', 'Modelo Kit', 'Tipo de Operacao', 'Quantidade', 'Observacao / Responsavel'])

    for m in movs:
        dt_str = ""
        if m.data_movimentacao:
            data_brasilia = m.data_movimentacao - timedelta(hours=3)
            dt_str = data_brasilia.strftime("%d/%m/%Y %H:%M:%S")

        writer.writerow([
            dt_str,
            m.codigo_kit,
            m.tipo_movimentacao,
            m.quantidade,
            m.observacao or '---'
        ])

    response = Response(
        "\ufeff" + output.getvalue(),
        mimetype="text/csv",
        headers={"Content-disposition": "attachment; filename=relatorio_movimentacoes_estoque.csv"}
    )
    return response

@api_bp.route('/estoque/exportar/<string:modelo_kit>', methods=['GET'])
def estoque_exportar_modelo(modelo_kit):
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    modelo_limpo = str(modelo_kit).strip()

    baixas = db.session.query(
        HistoricoBaixa.data_baixa,
        HistoricoBaixa.nome_beneficiario,
        HistoricoBaixa.id_colaborador,
        HistoricoBaixa.tipo_publico,
        HistoricoBaixa.nome_operador
    ).filter(
        HistoricoBaixa.modelo_baixa.ilike(modelo_limpo)
    ).order_by(
        HistoricoBaixa.data_baixa.desc()
    ).all()

    output = StringIO()
    writer = csv.writer(output, delimiter=';')

    writer.writerow(['Data/Hora Baixa', 'ID Colaborador', 'Beneficiario / Dependente', 'Publico', 'Operador Responsavel'])

    for b in baixas:
        dt_str = ""
        if b.data_baixa:
            data_brasilia = b.data_baixa - timedelta(hours=3)
            dt_str = data_brasilia.strftime("%d/%m/%Y %H:%M:%S")

        writer.writerow([
            dt_str,
            b.id_colaborador,
            b.nome_beneficiario or 'NÃO INFORMADO',
            b.tipo_publico,
            b.nome_operador or 'Sistema'
        ])

    response = Response(
        "\ufeff" + output.getvalue(),
        mimetype="text/csv",
        headers={"Content-disposition": f"attachment; filename=extrato_mochila_{modelo_limpo}.csv"}
    )
    return response

@api_bp.route('/validar-senha-admin', methods=['POST'])
def validar_senha_admin():
    id_user = session.get('usuario_id')
    if not id_user or session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso não autorizado.'}), 403

    data = request.json or {}
    senha = data.get('senha', '').strip()

    if not senha:
        return jsonify({'sucesso': False, 'mensagem': 'Por favor, informe sua senha de confirmação.'}), 400

    user = Usuario.query.get(id_user)
    if not user or not user.checar_senha(senha):
        return jsonify({'sucesso': False, 'mensagem': 'Senha de confirmação incorreta!'}), 401

    return jsonify({'sucesso': True, 'mensagem': 'Senha validada com sucesso!'}), 200


@api_bp.route('/verificar-sessao', methods=['GET'])
def verificar_sessao_ativa():
    user_id = session.get('usuario_id')
    token_local = session.get('session_token')

    if not user_id or not token_local:
        return jsonify({
            'sucesso': False,
            'sessao_expirada': False,
            'mensagem': 'Sessão não identificada.'
        }), 401

    db.session.expire_all()
    user = Usuario.query.get(user_id)

    if not user or not user.ativo:
        session.clear()
        return jsonify({
            'sucesso': False,
            'sessao_expirada': True,
            'mensagem': 'Sua conta foi desativada pelo administrador.'
        }), 401

    if user.session_token and user.session_token != token_local:
        session.clear()
        return jsonify({
            'sucesso': False,
            'sessao_expirada': True,
            'mensagem': 'Sua sessão foi encerrada pois um novo login foi realizado em outro dispositivo.'
        }), 401

    dados_perfil = carregar_dados_sessao_perfil(user)
    session['usuario_perfil'] = dados_perfil['usuario_perfil']
    session['usuario_perfil_id'] = dados_perfil['usuario_perfil_id']
    session['usuario_perfil_nome'] = dados_perfil['usuario_perfil_nome']
    session['usuario_permissoes'] = dados_perfil['usuario_permissoes']
    session['usuario_is_superadmin'] = dados_perfil['usuario_is_superadmin']

    return jsonify({
        'sucesso': True,
        'ativa': True,
        'permissoes': dados_perfil['usuario_permissoes'],
        'perfil_nome': dados_perfil['usuario_perfil_nome'],
    }), 200


@api_bp.route('/dashboard/versao', methods=['GET'])
def dashboard_versao():
    """
    Endpoint ultraleve (apenas índices/agregação simples) para detectar mudanças
    em tempo real sem onerar o pool do PostgreSQL com 12 aparelhos simultâneos.
    """
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False}), 403

    hb_stats = db.session.query(
        func.count(HistoricoBaixa.id_historico),
        func.coalesce(func.max(HistoricoBaixa.id_historico), 0)
    ).first()

    mov_stats = db.session.query(
        func.count(MovimentacaoEstoque.id_movimentacao),
        func.coalesce(func.max(MovimentacaoEstoque.id_movimentacao), 0)
    ).first()

    assinatura = f"{hb_stats[0]}_{hb_stats[1]}_{mov_stats[0]}_{mov_stats[1]}"
    return jsonify({'sucesso': True, 'versao': assinatura}), 200


@api_bp.route('/dashboard/metricas', methods=['GET'])
def dashboard_metricas():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    modelos_ordenados = sorted(MODELOS_OFICIAIS, key=len, reverse=True)
    padroes_modelos = {
        m: re.compile(r'\b' + re.escape(m) + r'\b', re.IGNORECASE)
        for m in modelos_ordenados
    }

    def classificar_etapa(modelo_str):
        cod = (modelo_str or "").strip().upper()
        if cod in ["ABELHA", "BORBOLETA", "CACHORRO", "DINOSSAURO", "UNICORNIO", "UNICÓRNIO"]:
            return "Educação Infantil"
        if cod.startswith("EFI-"):
            return "Ensino Fundamental 1"
        if cod.startswith("EFII-"):
            return "Ensino Fundamental 2"
        if cod.startswith("EM-"):
            return "Ensino Médio"
        return "Sobra / Não Reservado"

    def extrair_data_inscricao(data_str):
        """Converte '31/08/2026 17:54' ou '2026-09-16 08:39:24' para objeto date."""
        if not data_str:
            return None
        s = str(data_str).strip()
        for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                parte = s.split('.')[0] if '.' in s and '-' in s else s
                return datetime.strptime(parte, fmt).date()
            except ValueError:
                continue
        return None

    deps = RetiradaDependente.query.with_entities(
        RetiradaDependente.id_colaborador,
        RetiradaDependente.nome_colaborador,
        RetiradaDependente.qtd_kits,
        RetiradaDependente.resumo_kits,
        RetiradaDependente.detalhes_entregas,
        RetiradaDependente.data_geracao,
        RetiradaDependente.titulo_cargo,
        RetiradaDependente.titulo_centro_custo,
        RetiradaDependente.nome_filial
    ).all()

    jovens = RetiradaJovemAprendiz.query.with_entities(
        RetiradaJovemAprendiz.id_colaborador,
        RetiradaJovemAprendiz.qtd_kits,
        RetiradaJovemAprendiz.resumo_kits,
        RetiradaJovemAprendiz.detalhes_entregas,
        RetiradaJovemAprendiz.data_geracao,
        RetiradaJovemAprendiz.titulo_cargo,
        RetiradaJovemAprendiz.titulo_centro_custo,
        RetiradaJovemAprendiz.nome_filial
    ).all()

    base_analitica = []

    # Processamento de Dependentes
    for id_colab, nome_colab, qtd_kits, resumo, detalhes, dt_geracao, cargo, cc, filial in deps:
        qtd = qtd_kits or 1
        resumo_str = str(resumo or "")
        is_sobra = any(t in resumo_str.upper() for t in ["ÓRFÃOS", "ORFAOS", "AUTOMÁTICOS", "AUTOMATICOS"])
        dt_insc = extrair_data_inscricao(dt_geracao)

        det = detalhes or {}
        partes = resumo_str.split('|')
        entregues_neste_cartao = 0
        kits_info = []

        for i in range(qtd):
            chave = f"kit_{i}"
            info_kit = det.get(chave) if isinstance(det.get(chave), dict) else {}
            entregue = info_kit.get('entregue') is True

            if entregue:
                entregues_neste_cartao += 1
                mod_ent = (info_kit.get('modelo') or '').strip()
                etapa = classificar_etapa(mod_ent)
                kits_info.append({'ok': 1, 'etapa': etapa, 'mod': mod_ent})
            else:
                if is_sobra:
                    kits_info.append({'ok': 0, 'etapa': 'Sobra / Não Reservado', 'mod': '---'})
                else:
                    texto_parte = partes[i] if i < len(partes) else resumo_str
                    mod_esp = "---"
                    for m in modelos_ordenados:
                        if padroes_modelos[m].search(texto_parte):
                            mod_esp = m
                            break
                    etapa = classificar_etapa(mod_esp)
                    kits_info.append({'ok': 0, 'etapa': etapa, 'mod': mod_esp})

        base_analitica.append({
            'id': id_colab,
            'uid': f"DEP_{id_colab}",
            'nome': (nome_colab or 'NÃO INFORMADO').strip(),
            'pub': 'Dependente',
            'qtd': qtd,
            'ent': entregues_neste_cartao,
            'dt': dt_insc.isoformat() if dt_insc else None,
            'dt_br': dt_insc.strftime("%d/%m") if dt_insc else "Sem Data",
            'cargo': (cargo or "NÃO INFORMADO").strip(),
            'cc': (cc or "NÃO INFORMADO").strip(),
            'filial': (filial or "NÃO INFORMADO").strip(),
            'sobra': 1 if is_sobra else 0,
            'resumo': resumo_str,
            'kits': kits_info
        })

    # Processamento de Jovens Aprendizes
    for id_colab, qtd_kits, resumo, detalhes, dt_geracao, cargo, cc, filial in jovens:
        qtd = qtd_kits or 1
        resumo_str = str(resumo or "")
        primeira_parte = resumo_str.split('|')[0].strip()
        nome_jovem = primeira_parte.split('-')[0].strip() if '-' in primeira_parte else f"Jovem Aprendiz (ID {id_colab})"
        dt_insc = extrair_data_inscricao(dt_geracao)

        det = detalhes or {}
        entregues_neste_cartao = 0

        mod_esp = "---"
        for m in modelos_ordenados:
            if padroes_modelos[m].search(resumo_str):
                mod_esp = m
                break

        kits_info = []
        for i in range(qtd):
            chave = f"kit_{i}"
            info_kit = det.get(chave) if isinstance(det.get(chave), dict) else {}
            entregue = info_kit.get('entregue') is True

            if entregue:
                entregues_neste_cartao += 1
                mod_ent = (info_kit.get('modelo') or mod_esp).strip()
                etapa = classificar_etapa(mod_ent)
                kits_info.append({'ok': 1, 'etapa': etapa, 'mod': mod_ent})
            else:
                etapa = classificar_etapa(mod_esp)
                kits_info.append({'ok': 0, 'etapa': etapa, 'mod': mod_esp})

        base_analitica.append({
            'id': id_colab,
            'uid': f"JOV_{id_colab}",
            'nome': nome_jovem,
            'pub': 'Jovem Aprendiz',
            'qtd': qtd,
            'ent': entregues_neste_cartao,
            'dt': dt_insc.isoformat() if dt_insc else None,
            'dt_br': dt_insc.strftime("%d/%m") if dt_insc else "Sem Data",
            'cargo': (cargo or "NÃO INFORMADO").strip(),
            'cc': (cc or "NÃO INFORMADO").strip(),
            'filial': (filial or "NÃO INFORMADO").strip(),
            'sobra': 0,
            'resumo': resumo_str,
            'kits': kits_info
        })

    # Histórico de Baixas (Ritmo de Expedição e Divergências)
    baixas = HistoricoBaixa.query.with_entities(
        HistoricoBaixa.id_usuario,
        HistoricoBaixa.nome_operador,
        HistoricoBaixa.modelo_baixa,
        HistoricoBaixa.divergencia_modelo,
        HistoricoBaixa.modelo_esperado,
        HistoricoBaixa.data_baixa
    ).order_by(HistoricoBaixa.data_baixa.asc()).all()

    entregas_por_dia = {}
    entregas_por_hora = {f"{h:02d}h": 0 for h in range(7, 21)}
    operadores_map = {}
    total_divergencias = 0
    trocas_pares = {}

    for id_u, nome_op, mod_baixa, div_mod, mod_esp, dt_utc in baixas:
        op_nome = (nome_op or "Sistema").strip()
        op_key = str(id_u) if id_u else op_nome

        if op_key not in operadores_map:
            operadores_map[op_key] = {
                'nome': op_nome,
                'total': 0,
                'dias_ativos': set(),
                'por_dia': {},
                'ultima_baixa': None
            }

        operadores_map[op_key]['total'] += 1

        if dt_utc:
            dt_br = dt_utc - timedelta(hours=3)
            dia_chave = dt_br.strftime("%d/%m/%Y")
            hora_chave = f"{dt_br.hour:02d}h"

            entregas_por_dia[dia_chave] = entregas_por_dia.get(dia_chave, 0) + 1
            if hora_chave in entregas_por_hora:
                entregas_por_hora[hora_chave] += 1

            operadores_map[op_key]['dias_ativos'].add(dia_chave)
            operadores_map[op_key]['por_dia'][dia_chave] = operadores_map[op_key]['por_dia'].get(dia_chave, 0) + 1
            operadores_map[op_key]['ultima_baixa'] = dt_br.strftime("%d/%m/%Y %H:%M")

        if div_mod:
            total_divergencias += 1
            par_label = f"{mod_esp or '?'} → {mod_baixa}"
            trocas_pares[par_label] = trocas_pares.get(par_label, 0) + 1

    # Estoque Físico e Movimentações de Auditoria
    estoques = EstoqueKit.query.with_entities(
        EstoqueKit.codigo_kit,
        EstoqueKit.quantidade_disponivel,
        EstoqueKit.quantidade_baixada
    ).all()

    saldo_balcao_mapa = {
        cod: max(0, (disp or 0) - (baix or 0))
        for cod, disp, baix in estoques
    }

    movs_auditoria = db.session.query(
        MovimentacaoEstoque.data_movimentacao,
        EstoqueKit.codigo_kit,
        MovimentacaoEstoque.tipo_movimentacao,
        MovimentacaoEstoque.observacao
    ).join(
        EstoqueKit, MovimentacaoEstoque.id_estoque == EstoqueKit.id_estoque
    ).filter(
        MovimentacaoEstoque.tipo_movimentacao.in_(['REVOGACAO_ADMIN', 'SAIDA_CORRECAO'])
    ).order_by(
        MovimentacaoEstoque.data_movimentacao.desc()
    ).all()

    lista_correcoes = []
    lista_revogacoes = []

    for dt_m, cod_k, tipo_m, obs_m in movs_auditoria:
        dt_str = (dt_m - timedelta(hours=3)).strftime("%d/%m/%Y %H:%M") if dt_m else "---"
        reg_aud = {'data': dt_str, 'modelo': cod_k, 'observacao': obs_m or '---'}
        if tipo_m == 'SAIDA_CORRECAO':
            lista_correcoes.append(reg_aud)
        elif tipo_m == 'REVOGACAO_ADMIN':
            lista_revogacoes.append(reg_aud)

    dias_operacao = len(entregas_por_dia)
    total_baixas_registradas = len(baixas)
    media_por_dia = round(total_baixas_registradas / dias_operacao, 1) if dias_operacao > 0 else 0.0

    qtd_operadores_ativos = len(operadores_map)
    media_por_login = round(total_baixas_registradas / qtd_operadores_ativos, 1) if qtd_operadores_ativos > 0 else 0.0
    pct_divergencia = round((total_divergencias / total_baixas_registradas) * 100, 1) if total_baixas_registradas > 0 else 0.0

    dias_ordenados_chaves = list(entregas_por_dia.keys())
    series_operadores_diarias = []
    ranking_operadores = []

    for op in sorted(operadores_map.values(), key=lambda x: x['total'], reverse=True):
        dias_op = len(op['dias_ativos']) or 1
        part_pct = round((op['total'] / total_baixas_registradas) * 100, 1) if total_baixas_registradas > 0 else 0.0

        ranking_operadores.append({
            'nome': op['nome'],
            'total': op['total'],
            'participacao_pct': part_pct,
            'media_dia': round(op['total'] / dias_op, 1),
            'ultima_baixa': op['ultima_baixa'] or '---'
        })

        series_operadores_diarias.append({
            'nome': op['nome'],
            'dados': [op['por_dia'].get(d, 0) for d in dias_ordenados_chaves]
        })

    top_trocas = sorted(
        [{'troca': k, 'qtd': v} for k, v in trocas_pares.items()],
        key=lambda x: x['qtd'],
        reverse=True
    )[:6]

    return jsonify({
        'sucesso': True,
        'total_quadro_funcionarios': 9600,
        'modelos_oficiais': MODELOS_OFICIAIS,
        'saldo_balcao_mapa': saldo_balcao_mapa,
        'base_analitica': base_analitica,
        'operacao_stats': {
            'media_por_dia': media_por_dia,
            'dias_operacao': dias_operacao,
            'media_por_login': media_por_login,
            'operadores_ativos': qtd_operadores_ativos,
            'total_divergencias': total_divergencias,
            'pct_divergencia': pct_divergencia,
            'revogacoes_admin': len(lista_revogacoes),
            'correcoes_modelo': len(lista_correcoes),
            'top_trocas': top_trocas,
            'CORRECOES': lista_correcoes,
            'REVOGACOES': lista_revogacoes
        },
        'ritmo': {
            'dias_labels': [d[:5] for d in dias_ordenados_chaves],
            'dias_valores': [entregas_por_dia[d] for d in dias_ordenados_chaves],
            'series_operadores': series_operadores_diarias,
            'horas_labels': list(entregas_por_hora.keys()),
            'horas_valores': list(entregas_por_hora.values()),
            'ranking_operadores': ranking_operadores
        }
    }), 200

@api_bp.route('/estoque/saidas-gerais', methods=['GET'])
def listar_saidas_gerais():
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    try:
        baixas = db.session.query(
            HistoricoBaixa.data_baixa,
            HistoricoBaixa.modelo_baixa,
            HistoricoBaixa.nome_beneficiario,
            HistoricoBaixa.id_colaborador,
            HistoricoBaixa.tipo_publico,
            HistoricoBaixa.nome_operador
        ).order_by(
            HistoricoBaixa.data_baixa.desc()
        ).limit(500).all()

        lista = []
        for b in baixas:
            dt_str = ""
            if b.data_baixa:
                data_brasilia = b.data_baixa - timedelta(hours=3)
                dt_str = data_brasilia.strftime("%d/%m/%Y %H:%M:%S")

            lista.append({
                'data_baixa': dt_str,
                'modelo_kit': b.modelo_baixa or '---',
                'nome_beneficiario': b.nome_beneficiario or 'NÃO INFORMADO',
                'id_colaborador': b.id_colaborador or '',
                'tipo_publico': b.tipo_publico or 'Dependente',
                'nome_operador': b.nome_operador or 'Sistema'
            })

        return jsonify({'sucesso': True, 'saidas': lista}), 200
    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao consultar saídas: {str(e)}'}), 500


@api_bp.route('/estoque/reservas-modelo/<string:modelo_kit>', methods=['GET'])
def listar_reservas_por_modelo(modelo_kit):
    if session.get('usuario_perfil') != 'ADMIN':
        return jsonify({'sucesso': False, 'mensagem': 'Acesso negado.'}), 403

    modelo_alvo = str(modelo_kit).strip()
    termo_like = f"%{modelo_alvo}%"
    padrao_modelo = re.compile(r'\b' + re.escape(modelo_alvo) + r'\b', re.IGNORECASE)
    reservas_lista = []

    try:
        # 1. Consulta enxuta apenas nas colunas necessárias de RetiradaDependente
        deps = RetiradaDependente.query.with_entities(
            RetiradaDependente.id_colaborador,
            RetiradaDependente.nome_colaborador,
            RetiradaDependente.resumo_kits,
            RetiradaDependente.detalhes_entregas
        ).filter(
            RetiradaDependente.status != 'ENTREGUE',
            RetiradaDependente.resumo_kits.ilike(termo_like)
        ).all()

        for id_colab, nome_colab, resumo, detalhes in deps:
            resumo_str = str(resumo or "")
            resumo_upper = resumo_str.upper()
            if any(t in resumo_upper for t in ["ÓRFÃOS", "ORFAOS", "AUTOMÁTICOS", "AUTOMATICOS"]):
                continue

            det = detalhes or {}
            partes = resumo_str.split('|')

            for idx, parte in enumerate(partes):
                chave = f"kit_{idx}"
                if isinstance(det.get(chave), dict) and det[chave].get('entregue') is True:
                    continue

                parte_limpa = parte.strip()
                if not parte_limpa:
                    continue

                if padrao_modelo.search(parte_limpa):
                    nome_dep = parte_limpa.split('-')[0].strip() if '-' in parte_limpa else parte_limpa
                    reservas_lista.append({
                        'modelo_kit': modelo_alvo,
                        'nome_dependente': nome_dep,
                        'nome_titular': nome_colab or 'NÃO INFORMADO',
                        'id_colaborador': id_colab,
                        'tipo_publico': 'Dependente'
                    })

        # 2. Consulta enxuta apenas nas colunas necessárias de RetiradaJovemAprendiz
        jovens = RetiradaJovemAprendiz.query.with_entities(
            RetiradaJovemAprendiz.id_colaborador,
            RetiradaJovemAprendiz.qtd_kits,
            RetiradaJovemAprendiz.resumo_kits,
            RetiradaJovemAprendiz.detalhes_entregas
        ).filter(
            RetiradaJovemAprendiz.status != 'ENTREGUE',
            RetiradaJovemAprendiz.resumo_kits.ilike(termo_like)
        ).all()

        for id_colab, qtd_kits, resumo, detalhes in jovens:
            resumo_str = str(resumo or "")
            if not padrao_modelo.search(resumo_str):
                continue

            det = detalhes or {}
            qtd = qtd_kits or 1
            primeira_parte = resumo_str.split('|')[0].strip()
            nome_jovem = primeira_parte.split('-')[0].strip() if '-' in primeira_parte else f"Jovem Aprendiz (ID {id_colab})"

            for idx in range(qtd):
                chave = f"kit_{idx}"
                if isinstance(det.get(chave), dict) and det[chave].get('entregue') is True:
                    continue

                reservas_lista.append({
                    'modelo_kit': modelo_alvo,
                    'nome_dependente': nome_jovem,
                    'nome_titular': nome_jovem,
                    'id_colaborador': id_colab,
                    'tipo_publico': 'Jovem Aprendiz'
                })

        reservas_lista.sort(key=lambda x: x['nome_dependente'])

        return jsonify({
            'sucesso': True,
            'modelo': modelo_alvo,
            'total': len(reservas_lista),
            'reservas': reservas_lista
        }), 200

    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao consultar reservas: {str(e)}'}), 500