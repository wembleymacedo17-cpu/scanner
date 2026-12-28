
import uuid
from datetime import datetime, timedelta, timezone
from flask import Blueprint, jsonify, render_template, request, session
from sqlalchemy import func

from app.models import (
    Colaborador,
    EstoqueKit,
    InscricaoDependente,
    InscricaoJovemAprendiz,
    RetiradaDependente,
    RetiradaJovemAprendiz,
    db,
)
from app.services.acesso_service import requer_permissao
from app.services.campanha_config_service import obter_configuracao_campanha
from app.services.email_service import enviar_email_detalhado
from app.services.s3_docs_service import gerar_url_assinada_documento

revisao_rh_bp = Blueprint('revisao_rh', __name__)


def _formatar_dt_brasilia(dt: datetime | None, fmt: str = '%d/%m/%Y %H:%M') -> str:
    if not dt:
        return ''
    if dt.tzinfo is not None:
        dt_utc = dt.astimezone(timezone.utc).replace(tzinfo=None)
    else:
        dt_utc = dt
    dt_brasilia = dt_utc - timedelta(hours=3)
    return dt_brasilia.strftime(fmt)


def _agora_utc_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _nome_revisor() -> str:
    return session.get('usuario_nome') or session.get('usuario_email') or 'RH'


def _calcular_sobra_estoque(kit: EstoqueKit) -> int:
    total = int(getattr(kit, 'quantidade_total', 0) or 0)
    reservada = int(getattr(kit, 'quantidade_reservada', 0) or 0)
    entregue = int(getattr(kit, 'quantidade_entregue', 0) or 0)
    if hasattr(kit, 'sobra_livre') and not callable(kit.sobra_livre):
        try:
            return max(0, int(kit.sobra_livre or 0))
        except (TypeError, ValueError):
            pass
    return max(0, total - reservada - entregue)


def _listar_modelos_com_sobra(escolaridade: str) -> list[dict]:
    query = EstoqueKit.query
    if escolaridade and hasattr(EstoqueKit, 'escolaridade'):
        query = query.filter(func.lower(EstoqueKit.escolaridade) == escolaridade.strip().lower())
    if hasattr(EstoqueKit, 'ativo'):
        query = query.filter(EstoqueKit.ativo.is_(True))

    itens = []
    for kit in query.all():
        sobra = _calcular_sobra_estoque(kit)
        if sobra > 0:
            codigo = getattr(kit, 'codigo_kit', None) or getattr(kit, 'modelo_kit', None) or str(kit)
            itens.append({
                'codigo_kit': codigo,
                'sobra_livre': sobra,
            })
    itens.sort(key=lambda x: x['codigo_kit'])
    return itens


def _montar_documentos_com_url(urls_documentos_s3) -> list[dict]:
    docs = []
    if not isinstance(urls_documentos_s3, list):
        return docs
    for item in urls_documentos_s3:
        if not isinstance(item, dict):
            continue
        chave_s3 = item.get('chave_s3') or ''
        docs.append({
            'tipo': item.get('tipo') or 'documento',
            'nome': item.get('nome') or chave_s3.split('/')[-1],
            'chave_s3': chave_s3,
            'url_assinada': gerar_url_assinada_documento(chave_s3, expiracao_segundos=3600) if chave_s3 else None,
        })
    return docs


def _enviar_email_aprovacao(email_dest: str, nome_colab: str, nome_beneficiario: str, modelo_kit: str, campanha: str, link_base: str) -> tuple[bool, str]:
    if not email_dest:
        return False, 'E-mail de destino não informado.'
    link_qr = f"{link_base.rstrip('/')}/meu-qrcode"
    assunto = f'Inscrição Aprovada — Kit Escolar {campanha}'
    corpo = (
        f'Olá, {nome_colab}!\n\n'
        f'A documentação de {nome_beneficiario} foi aprovada pela equipe de RH.\n'
        f'Modelo do Kit: {modelo_kit}\n\n'
        f'Acesse seu QR Code para retirada no balcão:\n{link_qr}\n'
    )
    html = f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#f8fafc;padding:24px;color:#0f172a;">
        <div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:14px;padding:28px;">
            <h2 style="margin:0 0 8px 0;color:#15803d;">Inscrição Aprovada</h2>
            <p style="margin:0 0 14px 0;color:#475569;font-size:14px;">
                Olá, <strong>{nome_colab}</strong>! A documentação de <strong>{nome_beneficiario}</strong> foi aprovada pelo RH.
            </p>
            <div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:10px;padding:14px;margin-bottom:18px;">
                <div style="font-size:12px;color:#166534;font-weight:700;">MODELO RESERVADO / CONFIRMADO</div>
                <div style="font-size:18px;color:#14532d;font-weight:800;margin-top:4px;">{modelo_kit}</div>
            </div>
            <a href="{link_qr}" style="display:inline-block;background:#0284c7;color:#ffffff;text-decoration:none;font-weight:700;padding:12px 22px;border-radius:10px;font-size:14px;">
                Acessar Meu QR Code
            </a>
        </div>
    </div>
    """
    return enviar_email_detalhado(
        destinatarios=email_dest,
        assunto=assunto,
        corpo=corpo,
        html_body=html,
    )


def _enviar_email_reprovacao(email_dest: str, nome_colab: str, nome_beneficiario: str, motivo: str, campanha: str, link_base: str) -> tuple[bool, str]:
    if not email_dest:
        return False, 'E-mail de destino não informado.'
    link_insc = f"{link_base.rstrip('/')}/inscricao"
    assunto = f'Revisão Necessária — Kit Escolar {campanha}'
    corpo = (
        f'Olá, {nome_colab}.\n\n'
        f'A solicitação de {nome_beneficiario} não pôde ser aprovada pela equipe de RH.\n'
        f'Motivo: {motivo}\n\n'
        f'Caso necessário, você pode realizar um novo envio em:\n{link_insc}\n'
    )
    html = f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#f8fafc;padding:24px;color:#0f172a;">
        <div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:14px;padding:28px;">
            <h2 style="margin:0 0 8px 0;color:#b91c1c;">Inscrição Reprovada</h2>
            <p style="margin:0 0 14px 0;color:#475569;font-size:14px;">
                Olá, <strong>{nome_colab}</strong>. A documentação de <strong>{nome_beneficiario}</strong> não pôde ser aprovada nesta etapa.
            </p>
            <div style="background:#fef2f2;border:1px solid #fecaca;border-radius:10px;padding:14px;margin-bottom:18px;">
                <div style="font-size:12px;color:#991b1b;font-weight:700;">MOTIVO INFORMADO PELO RH</div>
                <div style="font-size:14px;color:#7f1d1d;margin-top:6px;line-height:1.45;">{motivo}</div>
            </div>
            <a href="{link_insc}" style="display:inline-block;background:#0f172a;color:#ffffff;text-decoration:none;font-weight:700;padding:12px 22px;border-radius:10px;font-size:14px;">
                Acessar Portal de Inscrição
            </a>
        </div>
    </div>
    """
    return enviar_email_detalhado(
        destinatarios=email_dest,
        assunto=assunto,
        corpo=corpo,
        html_body=html,
    )


def _criar_retirada_aprovada(tipo: str, insc, colab: Colaborador | None, modelo_kit: str) -> str:
    codigo_qr = uuid.uuid4().hex
    if tipo == 'jovem':
        registro = RetiradaJovemAprendiz(
            id_colaborador=insc.id_colaborador,
            nome_jovem=insc.nome_jovem,
            cpf=getattr(insc, 'cpf', None) or (colab.cpf if colab else None),
            modelo_kit=modelo_kit,
            escolaridade=insc.escolaridade,
            email=getattr(insc, 'email', None),
            codigo_qr=codigo_qr,
            origem_campanha=insc.campanha,
            retirado=False,
        )
    else:
        registro = RetiradaDependente(
            id_colaborador=insc.id_colaborador,
            nome_filho=insc.nome_filho,
            cpf=colab.cpf if colab else None,
            modelo_kit=modelo_kit,
            escolaridade=insc.escolaridade,
            email=getattr(insc, 'email', None),
            codigo_qr=codigo_qr,
            origem_campanha=insc.campanha,
            retirado=False,
        )
    db.session.add(registro)
    return codigo_qr


@revisao_rh_bp.route('/revisao-rh', methods=['GET'])
@requer_permissao('revisao_rh.acessar', api=False)
def pagina_revisao_rh():
    config = obter_configuracao_campanha()
    return render_template(
        'revisao_rh.html',
        campanha_atual=config.campanha_atual,
        controlar_estoque=bool(config.controlar_estoque_inscricao),
    )


@revisao_rh_bp.route('/api/revisao-rh/fila', methods=['GET'])
@requer_permissao('revisao_rh.acessar', api=True)
def get_fila_revisao_rh():
    config = obter_configuracao_campanha()
    status_filtro = (request.args.get('status') or 'PENDENTE_RH').strip().upper()
    id_edital = request.args.get('id_edital', type=int) or config.id_edital_ativo

    query_dep = InscricaoDependente.query.filter_by(id_edital=id_edital)
    query_jov = InscricaoJovemAprendiz.query.filter_by(id_edital=id_edital)

    if status_filtro and status_filtro != 'TODOS':
        query_dep = query_dep.filter_by(status_validacao=status_filtro)
        query_jov = query_jov.filter_by(status_validacao=status_filtro)

    deps = query_dep.order_by(InscricaoDependente.criado_em.asc()).all()
    jovens = query_jov.order_by(InscricaoJovemAprendiz.criado_em.asc()).all()

    crachas = {d.id_colaborador for d in deps} | {j.id_colaborador for j in jovens}
    colabs = {}
    if crachas:
        rows = Colaborador.query.filter(Colaborador.cracha.in_(crachas)).all()
        colabs = {c.cracha: c for c in rows}

    itens = []
    for d in deps:
        colab = colabs.get(d.id_colaborador)
        itens.append({
            'tipo': 'dependente',
            'id_inscricao': d.id_inscricao,
            'cracha': d.id_colaborador,
            'nome_colaborador': colab.nome if colab else f'Crachá {d.id_colaborador}',
            'cargo': colab.titulo_reduzido_cargo if colab else '',
            'filial': colab.nome_filial if colab else '',
            'nome_beneficiario': d.nome_filho,
            'data_nascimento': d.data_nascimento.strftime('%d/%m/%Y') if d.data_nascimento else '',
            'genero': d.genero,
            'escolaridade': d.escolaridade,
            'ano_escola': d.ano_escola,
            'fluxo_documento': getattr(d, 'fluxo_documento', '') or '',
            'modelo_kit_escolhido': d.modelo_kit_escolhido,
            'reservou_estoque': bool(d.reservou_estoque),
            'status_validacao': d.status_validacao,
            'motivo_ia': getattr(d, 'motivo_ia', '') or '',
            'email': getattr(d, 'email', '') or '',
            'telefone': getattr(d, 'telefone', '') or '',
            'campanha': d.campanha,
            'criado_em': _formatar_dt_brasilia(d.criado_em),
            'revisado_por': d.revisado_por or '',
            'revisado_em': _formatar_dt_brasilia(d.revisado_em),
            'documentos': _montar_documentos_com_url(d.urls_documentos_s3),
        })

    for j in jovens:
        colab = colabs.get(j.id_colaborador)
        itens.append({
            'tipo': 'jovem',
            'id_inscricao': j.id_inscricao,
            'cracha': j.id_colaborador,
            'nome_colaborador': colab.nome if colab else j.nome_jovem,
            'cargo': colab.titulo_reduzido_cargo if colab else 'Jovem Aprendiz',
            'filial': colab.nome_filial if colab else '',
            'nome_beneficiario': j.nome_jovem,
            'data_nascimento': j.data_nascimento.strftime('%d/%m/%Y') if j.data_nascimento else '',
            'genero': j.genero,
            'escolaridade': j.escolaridade,
            'ano_escola': j.ano_escola,
            'fluxo_documento': 'Jovem Aprendiz - Declaração Escolar',
            'modelo_kit_escolhido': j.modelo_kit_escolhido,
            'reservou_estoque': bool(j.reservou_estoque),
            'status_validacao': j.status_validacao,
            'motivo_ia': getattr(j, 'motivo_ia', '') or '',
            'email': getattr(j, 'email', '') or '',
            'telefone': getattr(j, 'telefone', '') or '',
            'campanha': j.campanha,
            'criado_em': _formatar_dt_brasilia(j.criado_em),
            'revisado_por': j.revisado_por or '',
            'revisado_em': _formatar_dt_brasilia(j.revisado_em),
            'documentos': _montar_documentos_com_url(j.urls_documentos_s3),
        })

    pendentes_total = (
        InscricaoDependente.query.filter_by(id_edital=id_edital, status_validacao='PENDENTE_RH').count()
        + InscricaoJovemAprendiz.query.filter_by(id_edital=id_edital, status_validacao='PENDENTE_RH').count()
    )

    return jsonify({
        'sucesso': True,
        'campanha_atual': config.campanha_atual,
        'controlar_estoque': bool(config.controlar_estoque_inscricao),
        'total_pendentes': pendentes_total,
        'itens': itens,
    }), 200


@revisao_rh_bp.route('/api/revisao-rh/modelos-disponiveis', methods=['GET'])
@requer_permissao('revisao_rh.acessar', api=True)
def get_modelos_disponiveis_rh():
    escolaridade = (request.args.get('escolaridade') or '').strip()
    return jsonify({
        'sucesso': True,
        'escolaridade': escolaridade,
        'modelos': _listar_modelos_com_sobra(escolaridade),
    }), 200


@revisao_rh_bp.route('/api/revisao-rh/aprovar', methods=['POST'])
@requer_permissao('revisao_rh.acessar', api=True)
def post_aprovar_revisao_rh():
    dados = request.get_json(silent=True) or {}
    tipo = (dados.get('tipo') or 'dependente').strip().lower()
    id_inscricao = dados.get('id_inscricao')
    modelo_substituto = (dados.get('modelo_kit_substituto') or '').strip()

    if not id_inscricao:
        return jsonify({'sucesso': False, 'mensagem': 'ID da inscrição não informado.'}), 400

    modelo_cls = InscricaoJovemAprendiz if tipo == 'jovem' else InscricaoDependente
    insc = db.session.query(modelo_cls).filter_by(id_inscricao=int(id_inscricao)).with_for_update().first()
    if not insc:
        db.session.rollback()
        return jsonify({'sucesso': False, 'mensagem': 'Inscrição não encontrada.'}), 404

    if insc.status_validacao != 'PENDENTE_RH':
        db.session.rollback()
        return jsonify({'sucesso': False, 'mensagem': f'Inscrição já processada ({insc.status_validacao}).'}), 409

    config = obter_configuracao_campanha()
    modelo_final = modelo_substituto or insc.modelo_kit_escolhido
    reservou = False

    if config.controlar_estoque_inscricao:
        kit = None
        if hasattr(EstoqueKit, 'codigo_kit'):
            kit = EstoqueKit.query.filter(
                func.lower(EstoqueKit.codigo_kit) == modelo_final.strip().lower()
            ).with_for_update().first()

        sobra = _calcular_sobra_estoque(kit) if kit else 0
        if not kit or sobra <= 0:
            alternativas = _listar_modelos_com_sobra(insc.escolaridade)
            db.session.rollback()
            return jsonify({
                'sucesso': False,
                'esgotado': True,
                'modelo_esgotado': modelo_final,
                'escolaridade': insc.escolaridade,
                'modelos_alternativos': alternativas,
                'mensagem': f'O modelo "{modelo_final}" esgotou enquanto aguardava revisão. Selecione um modelo substituto.',
            }), 409

        kit.quantidade_reservada = int(getattr(kit, 'quantidade_reservada', 0) or 0) + 1
        reservou = True

    colab = db.session.get(Colaborador, insc.id_colaborador)
    nome_benef = insc.nome_jovem if tipo == 'jovem' else insc.nome_filho
    nome_colab = colab.nome if colab else nome_benef

    insc.modelo_kit_escolhido = modelo_final
    insc.reservou_estoque = reservou
    insc.status_validacao = 'APROVADO_RH'
    insc.revisado_por = _nome_revisor()
    insc.revisado_em = _agora_utc_naive()

    _criar_retirada_aprovada(tipo, insc, colab, modelo_final)

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao aprovar inscrição: {e}'}), 500

    email_ok, email_erro = _enviar_email_aprovacao(
        email_dest=getattr(insc, 'email', '') or '',
        nome_colab=nome_colab,
        nome_beneficiario=nome_benef,
        modelo_kit=modelo_final,
        campanha=insc.campanha,
        link_base=request.url_root,
    )

    msg = f'Inscrição de {nome_benef} aprovada com sucesso ({modelo_final}).'
    if not email_ok and getattr(insc, 'email', None):
        msg += f' (Aviso: falha no e-mail: {email_erro})'

    return jsonify({
        'sucesso': True,
        'mensagem': msg,
        'reservou_estoque': reservou,
        'modelo_final': modelo_final,
        'email_enviado': email_ok,
    }), 200


@revisao_rh_bp.route('/api/revisao-rh/reprovar', methods=['POST'])
@requer_permissao('revisao_rh.acessar', api=True)
def post_reprovar_revisao_rh():
    dados = request.get_json(silent=True) or {}
    tipo = (dados.get('tipo') or 'dependente').strip().lower()
    id_inscricao = dados.get('id_inscricao')
    motivo = (dados.get('motivo') or '').strip()

    if not id_inscricao:
        return jsonify({'sucesso': False, 'mensagem': 'ID da inscrição não informado.'}), 400
    if len(motivo) < 5:
        return jsonify({'sucesso': False, 'mensagem': 'Informe o motivo da reprovação (mínimo de 5 caracteres).'}), 400

    modelo_cls = InscricaoJovemAprendiz if tipo == 'jovem' else InscricaoDependente
    insc = db.session.query(modelo_cls).filter_by(id_inscricao=int(id_inscricao)).with_for_update().first()
    if not insc:
        db.session.rollback()
        return jsonify({'sucesso': False, 'mensagem': 'Inscrição não encontrada.'}), 404

    if insc.status_validacao != 'PENDENTE_RH':
        db.session.rollback()
        return jsonify({'sucesso': False, 'mensagem': f'Inscrição já processada ({insc.status_validacao}).'}), 409

    colab = db.session.get(Colaborador, insc.id_colaborador)
    nome_benef = insc.nome_jovem if tipo == 'jovem' else insc.nome_filho
    nome_colab = colab.nome if colab else nome_benef

    insc.status_validacao = 'REPROVADO_RH'
    insc.motivo_ia = motivo
    insc.revisado_por = _nome_revisor()
    insc.revisado_em = _agora_utc_naive()

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao reprovar inscrição: {e}'}), 500

    email_ok, email_erro = _enviar_email_reprovacao(
        email_dest=getattr(insc, 'email', '') or '',
        nome_colab=nome_colab,
        nome_beneficiario=nome_benef,
        motivo=motivo,
        campanha=insc.campanha,
        link_base=request.url_root,
    )

    msg = f'Inscrição de {nome_benef} reprovada.'
    if not email_ok and getattr(insc, 'email', None):
        msg += f' (Aviso: falha no e-mail: {email_erro})'

    return jsonify({
        'sucesso': True,
        'mensagem': msg,
        'email_enviado': email_ok,
    }), 200

@revisao_rh_bp.route('/api/revisao-rh/metricas-edital', methods=['GET'])
@requer_permissao('revisao_rh.acessar', api=True)
def get_metricas_edital_rh():
    config = obter_configuracao_campanha()
    id_edital = request.args.get('id_edital', type=int) or config.id_edital_ativo

    deps = db.session.query(
        InscricaoDependente.id_colaborador,
        InscricaoDependente.status_validacao,
        InscricaoDependente.criado_em,
    ).filter(
        InscricaoDependente.id_edital == id_edital
    ).all()

    jovens = db.session.query(
        InscricaoJovemAprendiz.id_colaborador,
        InscricaoJovemAprendiz.status_validacao,
        InscricaoJovemAprendiz.criado_em,
    ).filter(
        InscricaoJovemAprendiz.id_edital == id_edital
    ).all()

    contagem_status = {
        'APROVADO_IA': 0,
        'APROVADO_RH': 0,
        'PENDENTE_RH': 0,
        'REPROVADO_RH': 0,
    }
    contagem_por_dia_iso: dict[str, int] = {}
    colaboradores_unicos: set[int] = set()

    def _processar_linhas(linhas):
        for cracha, status_val, criado_em in linhas:
            if cracha is not None:
                colaboradores_unicos.add(int(cracha))
            st = (status_val or 'PENDENTE_RH').strip().upper()
            contagem_status[st] = contagem_status.get(st, 0) + 1
            if criado_em:
                dt_utc = criado_em.astimezone(timezone.utc).replace(tzinfo=None) if criado_em.tzinfo else criado_em
                dt_br = dt_utc - timedelta(hours=3)
                chave_iso = dt_br.strftime('%Y-%m-%d')
                contagem_por_dia_iso[chave_iso] = contagem_por_dia_iso.get(chave_iso, 0) + 1

    _processar_linhas(deps)
    _processar_linhas(jovens)

    datas_ordenadas = sorted(contagem_por_dia_iso.keys())
    labels_dias = [datetime.strptime(d, '%Y-%m-%d').strftime('%d/%m') for d in datas_ordenadas]
    valores_dias = [contagem_por_dia_iso[d] for d in datas_ordenadas]

    hoje_br_iso = (_agora_utc_naive() - timedelta(hours=3)).strftime('%Y-%m-%d')
    inscricoes_hoje = contagem_por_dia_iso.get(hoje_br_iso, 0)

    pico_dia_label = '—'
    pico_dia_qtd = 0
    if datas_ordenadas:
        dia_pico_iso = max(datas_ordenadas, key=lambda d: contagem_por_dia_iso[d])
        pico_dia_label = datetime.strptime(dia_pico_iso, '%Y-%m-%d').strftime('%d/%m/%Y')
        pico_dia_qtd = contagem_por_dia_iso[dia_pico_iso]

    total_inscricoes = len(deps) + len(jovens)
    total_aprovadas = contagem_status['APROVADO_IA'] + contagem_status['APROVADO_RH']

    return jsonify({
        'sucesso': True,
        'id_edital': id_edital,
        'campanha_atual': config.campanha_atual,
        'ciclo_ano': config.ciclo_ano,
        'ano_escolar_referencia': config.ano_escolar_referencia,
        'atualizado_em_brasilia': _formatar_dt_brasilia(_agora_utc_naive(), '%d/%m/%Y %H:%M:%S'),
        'resumo': {
            'total_inscricoes': total_inscricoes,
            'colaboradores_unicos': len(colaboradores_unicos),
            'total_dependentes': len(deps),
            'total_jovens': len(jovens),
            'total_aprovadas': total_aprovadas,
            'aprovadas_ia': contagem_status['APROVADO_IA'],
            'aprovadas_rh': contagem_status['APROVADO_RH'],
            'pendentes_rh': contagem_status['PENDENTE_RH'],
            'reprovadas_rh': contagem_status['REPROVADO_RH'],
            'inscricoes_hoje': inscricoes_hoje,
            'pico_dia_label': pico_dia_label,
            'pico_dia_qtd': pico_dia_qtd,
        },
        'evolucao_diaria': {
            'labels': labels_dias,
            'valores': valores_dias,
        },
    }), 200