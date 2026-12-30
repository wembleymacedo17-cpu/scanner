import csv
import os
from collections import Counter
from io import StringIO

from flask import Blueprint, Response, jsonify, render_template, request, session

from app.models import InscricaoDependente, InscricaoJovemAprendiz

from datetime import datetime, timedelta, timezone
from app.models.models import db
from app.models.inscricao_models import ConfiguracaoModeloIA, LogTelemetriaIA
from app.services.acesso_service import requer_permissao, tem_permissao
from app.services.ia_documentos_service import (
    MODELOS_GEMINI_FALLBACK_FIXOS,
    obter_modelos_gemini_ativos,
    testar_modelos_ia_ao_vivo,
)

from app.services.campanha_config_service import (
    ativar_edital,
    atualizar_configuracao_campanha,
    criar_edital,
    listar_editais,
    obter_configuracao_campanha,
    obter_resumo_pre_virada,
)



from app.services.s3_docs_service import (
    EXTENSOES_IMAGEM_KIT,
    carregar_catalogo_edital,
    excluir_imagem_kit,
    listar_urls_imagens_kits,
    renomear_imagem_kit,
    salvar_catalogo_edital,
    upload_imagem_kit,
)


import gzip
import json
from app.models.inscricao_models import LogSyncColaborador
from app.services.sync_colaboradores_service import (
    executar_sync_colaboradores,
    validar_token_sync,
)


config_campanha_bp = Blueprint('config_campanha', __name__)

CATALOGO_PADRAO_KITS = {
    'Educação Infantil': ['Dinossauro', 'Abelha', 'Borboleta', 'Unicornio', 'Cachorro'],
    'Ensino Fundamental I': [f'EFI-{i}' for i in range(1, 12)],
    'Ensino Fundamental II': [f'EFII-{i}' for i in range(1, 17)],
    'Ensino Médio': [f'EM-{i}' for i in range(1, 14)],
}


MODELOS_GEMINI_DISPONIVEIS = [
    'gemini-3.1-flash-lite',
    'gemini-3.6-flash',
    'gemini-3.5-flash-lite',
    'gemini-2.5-flash',
    'gemini-2.5-flash-lite',
]

def _usuario_eh_admin() -> bool:
    return session.get('usuario_perfil') == 'ADMIN'


def _nome_usuario_logado() -> str:
    return session.get('usuario_nome') or session.get('usuario_email') or 'admin'


def _permissoes_hubs_config() -> dict:
    return {
        'editais': tem_permissao('config.editais'),
        'bolsas': tem_permissao('config.bolsas'),
        'ia_modelos': tem_permissao('config.ia_modelos'),
        'reciclagem': tem_permissao('config.reciclagem'),
    }


def _formatar_dt_brasilia_cfg(dt: datetime | None) -> str:
    if not dt:
        return ''
    dt_utc = dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
    return (dt_utc - timedelta(hours=3)).strftime('%d/%m/%Y %H:%M:%S')


@config_campanha_bp.route('/configuracoes', methods=['GET'])
def pagina_configuracoes_globais():
    if not session.get('usuario_id'):
        return render_template('login.html'), 403
    hubs = _permissoes_hubs_config()
    if not any(hubs.values()):
        return render_template('login.html'), 403
    return render_template('configuracoes_globais.html', permissoes_hubs=hubs)


@config_campanha_bp.route('/api/campanha/ia-modelos', methods=['GET'])
@requer_permissao('config.ia_modelos', api=True)
def get_ia_modelos_config():
    cfg = ConfiguracaoModeloIA.query.filter_by(id=1).first()
    modelos_ativos = obter_modelos_gemini_ativos()

    limite = datetime.now(timezone.utc) - timedelta(days=7)
    logs = LogTelemetriaIA.query.filter(LogTelemetriaIA.criado_em >= limite).order_by(LogTelemetriaIA.criado_em.desc()).all()

    mapa_stats = {}
    for mod in modelos_ativos:
        mapa_stats[mod] = {
            'modelo': mod,
            'total_chamadas': 0,
            'sucessos': 0,
            'retries': 0,
            'fallbacks': 0,
            'erros': 0,
            'soma_latencia_ms': 0,
            'ultimo_status': None,
            'ultima_chamada': None,
        }

    for log in logs:
        st = mapa_stats.setdefault(log.modelo, {
            'modelo': log.modelo,
            'total_chamadas': 0,
            'sucessos': 0,
            'retries': 0,
            'fallbacks': 0,
            'erros': 0,
            'soma_latencia_ms': 0,
            'ultimo_status': None,
            'ultima_chamada': None,
        })
        st['total_chamadas'] += 1
        st['soma_latencia_ms'] += int(log.latencia_ms or 0)
        if log.status == 'SUCESSO':
            st['sucessos'] += 1
        elif log.status == 'RETRY':
            st['retries'] += 1
        elif log.status == 'FALLBACK':
            st['fallbacks'] += 1
        else:
            st['erros'] += 1
        if st['ultimo_status'] is None:
            st['ultimo_status'] = log.status
            st['ultima_chamada'] = _formatar_dt_brasilia_cfg(log.criado_em)

    desempenho = []
    for info in mapa_stats.values():
        total = info['total_chamadas']
        taxa_sucesso = round((info['sucessos'] / total) * 100, 1) if total > 0 else 0.0
        latencia_media = int(round(info['soma_latencia_ms'] / total)) if total > 0 else 0
        desempenho.append({
            'modelo': info['modelo'],
            'total_chamadas': total,
            'sucessos': info['sucessos'],
            'retries': info['retries'],
            'fallbacks': info['fallbacks'],
            'erros': info['erros'],
            'taxa_sucesso_pct': taxa_sucesso,
            'latencia_media_ms': latencia_media,
            'ultimo_status': info['ultimo_status'] or 'SEM DADOS',
            'ultima_chamada': info['ultima_chamada'] or '—',
        })

    return jsonify({
        'sucesso': True,
        'modelos_ordem': modelos_ativos,
        'modelos_padrao': list(MODELOS_GEMINI_FALLBACK_FIXOS),
        'modelos_disponiveis': list(MODELOS_GEMINI_DISPONIVEIS),
        'atualizado_por': cfg.atualizado_por if cfg else 'padrão (.env)',
        'atualizado_em': _formatar_dt_brasilia_cfg(cfg.atualizado_em) if cfg else '—',
        'desempenho': desempenho,
    }), 200


@config_campanha_bp.route('/api/campanha/ia-modelos', methods=['PUT'])
@requer_permissao('config.ia_modelos', api=True)
def put_ia_modelos_config():
    dados = request.get_json(silent=True) or {}
    bruto = dados.get('modelos_ordem') or []
    if not isinstance(bruto, list):
        return jsonify({'sucesso': False, 'mensagem': 'Informe uma lista válida de modelos.'}), 400

    modelos_limpos = []
    vistos = set()
    for item in bruto:
        nome = str(item or '').strip()
        if not nome or nome in vistos:
            continue
        vistos.add(nome)
        modelos_limpos.append(nome[:80])

    if not modelos_limpos:
        return jsonify({'sucesso': False, 'mensagem': 'Mantenha pelo menos 1 modelo ativo na lista.'}), 400

    cfg = ConfiguracaoModeloIA.query.filter_by(id=1).first()
    if cfg is None:
        cfg = ConfiguracaoModeloIA(
            id=1,
            modelos_ordem=modelos_limpos,
            atualizado_por=_nome_usuario_logado(),
            atualizado_em=datetime.now(timezone.utc),
        )
        db.session.add(cfg)
    else:
        cfg.modelos_ordem = modelos_limpos
        cfg.atualizado_por = _nome_usuario_logado()
        cfg.atualizado_em = datetime.now(timezone.utc)

    db.session.commit()
    return jsonify({
        'sucesso': True,
        'mensagem': 'Ordem de modelos de IA atualizada com sucesso!',
        'modelos_ordem': modelos_limpos,
        'atualizado_por': cfg.atualizado_por,
        'atualizado_em': _formatar_dt_brasilia_cfg(cfg.atualizado_em),
    }), 200


@config_campanha_bp.route('/api/campanha/ia-modelos/testar', methods=['POST'])
@requer_permissao('config.ia_modelos', api=True)
def post_testar_ia_modelos():
    dados = request.get_json(silent=True) or {}
    modelos = dados.get('modelos_ordem')
    if isinstance(modelos, list):
        modelos = [str(m).strip() for m in modelos if str(m).strip()]
    else:
        modelos = None
    try:
        resultados = testar_modelos_ia_ao_vivo(modelos)
        return jsonify({'sucesso': True, 'resultados': resultados}), 200
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'Erro ao testar modelos: {exc}'}), 500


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


@config_campanha_bp.route('/api/campanha/kits-imagens', methods=['GET'])
def get_kits_imagens():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    config = obter_configuracao_campanha()
    codigo_edital = request.args.get('codigo_edital') or config.campanha_atual
    catalogo_edital = carregar_catalogo_edital(codigo_edital, CATALOGO_PADRAO_KITS)
    urls_mapa = listar_urls_imagens_kits(codigo_edital)

    catalogo_resposta = {}
    for escolaridade, modelos in catalogo_edital.items():
        catalogo_resposta[escolaridade] = [
            {
                'codigo_kit': nome,
                'url_imagem': urls_mapa.get(nome.replace(' ', '')),
            }
            for nome in modelos
        ]

    return jsonify({
        'sucesso': True,
        'codigo_edital': codigo_edital,
        'catalogo': catalogo_resposta,
    }), 200


@config_campanha_bp.route('/api/campanha/kits-imagens/upload', methods=['POST'])
def post_upload_imagem_kit():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    if 'arquivo' not in request.files:
        return jsonify({'sucesso': False, 'mensagem': 'Nenhum arquivo enviado.'}), 400

    arquivo = request.files['arquivo']
    codigo_kit = (request.form.get('codigo_kit') or '').strip()
    if not codigo_kit:
        return jsonify({'sucesso': False, 'mensagem': 'Código do kit não informado.'}), 400

    ext = os.path.splitext(arquivo.filename or '')[1].lower()
    if ext not in EXTENSOES_IMAGEM_KIT:
        return jsonify({'sucesso': False, 'mensagem': 'Envie apenas imagem PNG, JPG, JPEG ou WEBP.'}), 400

    config = obter_configuracao_campanha()
    codigo_edital = (request.form.get('codigo_edital') or config.campanha_atual).strip()

    chave = upload_imagem_kit(
        file_bytes=arquivo.read(),
        nome_original=arquivo.filename,
        mime_type=arquivo.mimetype,
        codigo_edital=codigo_edital,
        codigo_kit=codigo_kit,
    )

    if not chave:
        return jsonify({'sucesso': False, 'mensagem': 'Erro ao enviar imagem para o S3.'}), 500

    urls_mapa = listar_urls_imagens_kits(codigo_edital)
    return jsonify({
        'sucesso': True,
        'mensagem': f'Imagem de "{codigo_kit}" atualizada no edital {codigo_edital}.',
        'codigo_kit': codigo_kit,
        'chave_s3': chave,
        'url_imagem': urls_mapa.get(codigo_kit.replace(' ', '')),
    }), 200


@config_campanha_bp.route('/api/campanha/kits-catalogo/adicionar', methods=['POST'])
def post_adicionar_kit_catalogo():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    dados = request.get_json(silent=True) or {}
    escolaridade = (dados.get('escolaridade') or '').strip()
    nome_kit = (dados.get('nome_kit') or '').strip()

    if not escolaridade or not nome_kit:
        return jsonify({'sucesso': False, 'mensagem': 'Informe a escolaridade e o nome da bolsa.'}), 400

    config = obter_configuracao_campanha()
    codigo_edital = (dados.get('codigo_edital') or config.campanha_atual).strip()
    catalogo = carregar_catalogo_edital(codigo_edital, CATALOGO_PADRAO_KITS)

    lista = catalogo.setdefault(escolaridade, [])
    if any(x.lower() == nome_kit.lower() for x in lista):
        return jsonify({'sucesso': False, 'mensagem': f'Já existe uma bolsa chamada "{nome_kit}" nesta etapa.'}), 400

    lista.append(nome_kit)
    if not salvar_catalogo_edital(codigo_edital, catalogo):
        return jsonify({'sucesso': False, 'mensagem': 'Erro ao salvar catálogo no S3.'}), 500

    return jsonify({'sucesso': True, 'mensagem': f'Bolsa "{nome_kit}" adicionada em {escolaridade}.'}), 201


@config_campanha_bp.route('/api/campanha/kits-catalogo/renomear', methods=['PUT'])
def put_renomear_kit_catalogo():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    dados = request.get_json(silent=True) or {}
    escolaridade = (dados.get('escolaridade') or '').strip()
    nome_antigo = (dados.get('nome_antigo') or '').strip()
    nome_novo = (dados.get('nome_novo') or '').strip()

    if not escolaridade or not nome_antigo or not nome_novo:
        return jsonify({'sucesso': False, 'mensagem': 'Informe escolaridade, nome atual e novo nome.'}), 400

    config = obter_configuracao_campanha()
    codigo_edital = (dados.get('codigo_edital') or config.campanha_atual).strip()
    catalogo = carregar_catalogo_edital(codigo_edital, CATALOGO_PADRAO_KITS)

    lista = catalogo.get(escolaridade, [])
    if nome_antigo not in lista:
        return jsonify({'sucesso': False, 'mensagem': 'Bolsa não encontrada nesta etapa.'}), 404

    if nome_antigo.lower() != nome_novo.lower() and any(x.lower() == nome_novo.lower() for x in lista):
        return jsonify({'sucesso': False, 'mensagem': f'Já existe uma bolsa chamada "{nome_novo}".'}), 400

    idx = lista.index(nome_antigo)
    lista[idx] = nome_novo

    if not salvar_catalogo_edital(codigo_edital, catalogo):
        return jsonify({'sucesso': False, 'mensagem': 'Erro ao salvar catálogo no S3.'}), 500

    renomear_imagem_kit(codigo_edital, nome_antigo, nome_novo)
    return jsonify({'sucesso': True, 'mensagem': f'Bolsa renomeada para "{nome_novo}".'}), 200


@config_campanha_bp.route('/api/campanha/kits-catalogo/remover', methods=['DELETE'])
def delete_remover_kit_catalogo():
    if not _usuario_eh_admin():
        return jsonify({'sucesso': False, 'mensagem': 'Acesso restrito a administradores.'}), 403

    dados = request.get_json(silent=True) or {}
    escolaridade = (dados.get('escolaridade') or '').strip()
    nome_kit = (dados.get('nome_kit') or '').strip()

    if not escolaridade or not nome_kit:
        return jsonify({'sucesso': False, 'mensagem': 'Informe escolaridade e nome da bolsa.'}), 400

    config = obter_configuracao_campanha()
    codigo_edital = (dados.get('codigo_edital') or config.campanha_atual).strip()
    catalogo = carregar_catalogo_edital(codigo_edital, CATALOGO_PADRAO_KITS)

    lista = catalogo.get(escolaridade, [])
    if nome_kit not in lista:
        return jsonify({'sucesso': False, 'mensagem': 'Bolsa não encontrada.'}), 404

    lista.remove(nome_kit)
    if not salvar_catalogo_edital(codigo_edital, catalogo):
        return jsonify({'sucesso': False, 'mensagem': 'Erro ao atualizar catálogo no S3.'}), 500

    excluir_imagem_kit(codigo_edital, nome_kit)
    return jsonify({'sucesso': True, 'mensagem': f'Bolsa "{nome_kit}" removida.'}), 200


MAX_SYNC_PAYLOAD_BYTES = 50 * 1024 * 1024


@config_campanha_bp.route('/api/campanha/colaboradores/sync-senior', methods=['POST'])
def post_sync_colaboradores_senior():
    ok_token, status_token, msg_token = validar_token_sync(request.headers.get('X-Sync-Token'))
    if not ok_token:
        return jsonify({'sucesso': False, 'mensagem': msg_token}), status_token

    try:
        raw_body = request.get_data(cache=False) or b''
        encoding = (request.headers.get('Content-Encoding') or '').lower()
        if 'gzip' in encoding:
            raw_body = gzip.decompress(raw_body)
        if len(raw_body) > MAX_SYNC_PAYLOAD_BYTES:
            return jsonify({'sucesso': False, 'mensagem': 'Payload excede o limite permitido.'}), 413
        dados = json.loads(raw_body.decode('utf-8')) if raw_body else {}
    except Exception as exc:
        return jsonify({'sucesso': False, 'mensagem': f'JSON/gzip inválido: {exc}'}), 400

    registros = dados.get('colaboradores')
    if not isinstance(registros, list):
        return jsonify({'sucesso': False, 'mensagem': 'Campo "colaboradores" deve ser uma lista.'}), 400

    origem = str(dados.get('origem') or 'AGENTE_SENIOR').strip()
    executado_por = str(dados.get('executado_por') or '').strip() or None
    metadados = dados.get('metadados') if isinstance(dados.get('metadados'), dict) else {}

    ok, msg, resumo, status_http = executar_sync_colaboradores(
        registros_brutos=registros,
        origem=origem,
        executado_por=executado_por,
        metadados=metadados,
    )
    return jsonify({'sucesso': ok, 'mensagem': msg, 'resumo': resumo}), status_http


@config_campanha_bp.route('/api/campanha/colaboradores/sync-logs', methods=['GET'])
@requer_permissao('config.editais', api=True)
def get_sync_colaboradores_logs():
    logs = (
        LogSyncColaborador.query
        .order_by(LogSyncColaborador.id.desc())
        .limit(20)
        .all()
    )
    lista = []
    for item in logs:
        d = item.to_dict()
        if item.criado_em:
            d['criado_em_br'] = (item.criado_em - timedelta(hours=3)).strftime('%d/%m/%Y %H:%M:%S')
        else:
            d['criado_em_br'] = '---'
        lista.append(d)
    return jsonify({'sucesso': True, 'logs': lista}), 200