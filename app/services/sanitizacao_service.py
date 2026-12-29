from datetime import datetime, timezone
from difflib import SequenceMatcher
import json
import os
import re
import unicodedata

from app.models import (
    db,
    AuditoriaSanitizacao,
    LogAuditoriaInscricao,
    RetiradaDependente,
    RetiradaJovemAprendiz,
)
from app.services.dtl_service import ponto_salvamento, transacao_dtl
from app.services.estoque_service import recalibrar_estoque
from app.services.ia_documentos_service import obter_modelos_gemini_ativos

RE_ORFAOS = re.compile(r'ÓRFÃOS|ORFAOS|AUTOMÁTICOS|AUTOMATICOS', re.IGNORECASE)
RE_MULTI_ESPACO = re.compile(r'\s+')
SIMILARIDADE_MIN_FUZZY = 0.75
SIMILARIDADE_MAX_FUZZY = 0.999


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _normalizar_nome(texto: str) -> str:
    valor = str(texto or '').strip().upper()
    valor = unicodedata.normalize('NFKD', valor)
    valor = ''.join(c for c in valor if not unicodedata.combining(c))
    valor = re.sub(r'[^A-Z\s]', ' ', valor)
    return RE_MULTI_ESPACO.sub(' ', valor).strip()


def _extrair_itens_resumo(resumo_raw: str) -> tuple[bool, list[dict]]:
    resumo = str(resumo_raw or '').strip()
    if not resumo:
        return False, []

    eh_orfao = bool(RE_ORFAOS.search(resumo))
    partes = [RE_MULTI_ESPACO.sub(' ', p).strip() for p in resumo.split('|')]
    itens = []

    if eh_orfao:
        for parte in partes:
            if not parte:
                continue
            conteudo = parte.split(':', 1)[1].strip() if ':' in parte else re.sub(
                r'Kits\s+Autom[aá]ticos\s*(\([OÓ]rf[aã]os\))?',
                '',
                parte,
                flags=re.IGNORECASE,
            ).lstrip(':- ').strip()
            for nome in conteudo.split(','):
                nome_limpo = RE_MULTI_ESPACO.sub(' ', nome).strip()
                if nome_limpo:
                    itens.append({
                        'nome': nome_limpo,
                        'nome_norm': _normalizar_nome(nome_limpo),
                        'raw': nome_limpo,
                    })
    else:
        for parte in partes:
            if not parte:
                continue
            nome = parte.split('-', 1)[0].strip() or parte
            itens.append({
                'nome': nome,
                'nome_norm': _normalizar_nome(nome),
                'raw': parte,
            })

    return eh_orfao, itens


def _reconstruir_resumo(eh_orfao: bool, itens: list[dict]) -> str:
    if eh_orfao:
        nomes = ', '.join(i['nome'] for i in itens if i.get('nome'))
        return f'Kits Automáticos (Órfãos): {nomes}' if nomes else ''
    return ' | '.join(i['raw'] for i in itens if i.get('raw'))


def _avaliar_par_com_ia(nome_a: str, nome_b: str, contexto: str) -> dict | None:
    api_key = (os.getenv('GEMINI_API_KEY') or '').strip()
    if not api_key:
        return None

    try:
        from google import genai
        from google.genai import types
    except Exception:
        return None

    client = genai.Client(api_key=api_key)
    modelos = obter_modelos_gemini_ativos()
    prompt = (
        'Você é um auditor de cadastro de dependentes escolares. '
        'Compare os dois nomes abaixo no contexto informado e diferencie '
        'duplicata real (erro de digitação, abreviação, acento ou sobrenome faltando) '
        'de irmãos diferentes/gêmeos (ex.: Enzo Gabriel vs Enzo Miguel).\n'
        f'Contexto: {contexto}\n'
        f'Nome A: {nome_a}\n'
        f'Nome B: {nome_b}\n'
        'Responda exclusivamente em JSON com as chaves: '
        'classificacao ("DUPLICADO_CERTO", "ORFAO_ABSORVER", "POSSIVEL_GEMEO_MANTER" ou "CORRIGIR_TEXTO"), '
        'confianca (float entre 0 e 1) e justificativa (string curta em português).'
    )

    schema = {
        'type': 'OBJECT',
        'properties': {
            'classificacao': {'type': 'STRING'},
            'confianca': {'type': 'NUMBER'},
            'justificativa': {'type': 'STRING'},
        },
        'required': ['classificacao', 'confianca', 'justificativa'],
    }

    for modelo in modelos:
        try:
            resp = client.models.generate_content(
                model=modelo,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type='application/json',
                    response_schema=schema,
                    temperature=0.0,
                ),
            )
            dados = json.loads(resp.text or '{}')
            if dados.get('classificacao'):
                dados['modelo_ia'] = modelo
                return dados
        except Exception:
            continue
    return None


def auditar_sanitizacao_retiradas(usar_ia_fuzzy: bool = False, limite_ia: int = 15) -> dict:
    achados = []
    chamadas_ia = 0
    mapa_por_cracha: dict[int, list[dict]] = {}

    for tipo_pub, ret_cls in (
        ('Dependente', RetiradaDependente),
        ('Jovem Aprendiz', RetiradaJovemAprendiz),
    ):
        registros = ret_cls.query.filter(ret_cls.status != 'CANCELADO_DESLIGADO').all()
        for reg in registros:
            resumo_orig = str(reg.resumo_kits or '')
            eh_orfao, itens = _extrair_itens_resumo(resumo_orig)
            mapa_por_cracha.setdefault(int(reg.id_colaborador), []).append({
                'tipo_publico': tipo_pub,
                'id_retirada': reg.id_retirada,
                'codigo_retirada': reg.codigo_retirada,
                'cracha': int(reg.id_colaborador),
                'status': reg.status,
                'eh_orfao': eh_orfao,
                'resumo_original': resumo_orig,
                'qtd_kits_original': int(reg.qtd_kits or 0),
                'itens': itens,
            })

            if not itens:
                continue

            vistos = set()
            unicos = []
            duplicados = []
            for item in itens:
                chave = item['nome_norm']
                if chave and chave in vistos:
                    duplicados.append(item['nome'])
                else:
                    if chave:
                        vistos.add(chave)
                    unicos.append(item)

            if duplicados:
                novo_resumo = _reconstruir_resumo(eh_orfao, unicos)
                nova_qtd = max(1, len(unicos))
                achados.append({
                    'chave': f'DUP:{tipo_pub}:{reg.id_retirada}',
                    'tipo_publico': tipo_pub,
                    'id_retirada': reg.id_retirada,
                    'codigo_retirada': reg.codigo_retirada,
                    'cracha': int(reg.id_colaborador),
                    'tipo_inconsistencia': 'DUPLICADO_INTERNO',
                    'origem_deteccao': 'REGEX',
                    'confianca': 0.99,
                    'justificativa': f'Nome(s) duplicado(s) no mesmo cartão: {", ".join(duplicados)}.',
                    'antes': {'resumo_kits': resumo_orig, 'qtd_kits': int(reg.qtd_kits or 0)},
                    'depois': {'resumo_kits': novo_resumo, 'qtd_kits': nova_qtd},
                    'status_retirada': reg.status,
                })
                continue

            resumo_limpo = _reconstruir_resumo(eh_orfao, itens)
            qtd_esperada = len(itens)
            if ('||' in resumo_orig) or (resumo_orig.strip() != resumo_limpo and RE_MULTI_ESPACO.sub(' ', resumo_orig).strip() != resumo_limpo):
                achados.append({
                    'chave': f'FMT:{tipo_pub}:{reg.id_retirada}',
                    'tipo_publico': tipo_pub,
                    'id_retirada': reg.id_retirada,
                    'codigo_retirada': reg.codigo_retirada,
                    'cracha': int(reg.id_colaborador),
                    'tipo_inconsistencia': 'FORMATACAO_SUJA',
                    'origem_deteccao': 'REGEX',
                    'confianca': 0.95,
                    'justificativa': 'Espaçamento ou delimitador inconsistente no resumo_kits.',
                    'antes': {'resumo_kits': resumo_orig, 'qtd_kits': int(reg.qtd_kits or 0)},
                    'depois': {'resumo_kits': resumo_limpo, 'qtd_kits': qtd_esperada},
                    'status_retirada': reg.status,
                })
            elif int(reg.qtd_kits or 0) != qtd_esperada and not eh_orfao:
                achados.append({
                    'chave': f'QTD:{tipo_pub}:{reg.id_retirada}',
                    'tipo_publico': tipo_pub,
                    'id_retirada': reg.id_retirada,
                    'codigo_retirada': reg.codigo_retirada,
                    'cracha': int(reg.id_colaborador),
                    'tipo_inconsistencia': 'DIVERGENCIA_QTD',
                    'origem_deteccao': 'REGEX',
                    'confianca': 0.9,
                    'justificativa': f'qtd_kits ({reg.qtd_kits}) difere da quantidade de itens ({qtd_esperada}) em resumo_kits.',
                    'antes': {'resumo_kits': resumo_orig, 'qtd_kits': int(reg.qtd_kits or 0)},
                    'depois': {'resumo_kits': resumo_limpo, 'qtd_kits': qtd_esperada},
                    'status_retirada': reg.status,
                })

            for i in range(len(itens)):
                for j in range(i + 1, len(itens)):
                    na, nb = itens[i]['nome_norm'], itens[j]['nome_norm']
                    if not na or not nb or na == nb:
                        continue
                    ratio = SequenceMatcher(None, na, nb).ratio()
                    if SIMILARIDADE_MIN_FUZZY <= ratio < SIMILARIDADE_MAX_FUZZY:
                        origem = 'REGEX'
                        confianca = round(ratio, 3)
                        justificativa = f'Nomes parecidos ({round(ratio * 100)}%) no mesmo cartão: "{itens[i]["nome"]}" vs "{itens[j]["nome"]}".'
                        classificacao = 'SIMILARIDADE_FUZZY'

                        if usar_ia_fuzzy and chamadas_ia < limite_ia:
                            chamadas_ia += 1
                            parecer = _avaliar_par_com_ia(
                                itens[i]['nome'],
                                itens[j]['nome'],
                                f'Mesmo crachá {reg.id_colaborador} ({tipo_pub}), cartão {"ÓRFÃO" if eh_orfao else "NORMAL"}.',
                            )
                            if parecer:
                                origem = 'AGENTE_IA'
                                confianca = float(parecer.get('confianca') or ratio)
                                classificacao = str(parecer.get('classificacao') or 'SIMILARIDADE_FUZZY')
                                justificativa = str(parecer.get('justificativa') or justificativa)

                        unicos_fuzzy = [itens[k] for k in range(len(itens)) if k != j]
                        achados.append({
                            'chave': f'FUZ:{tipo_pub}:{reg.id_retirada}:{i}:{j}',
                            'tipo_publico': tipo_pub,
                            'id_retirada': reg.id_retirada,
                            'codigo_retirada': reg.codigo_retirada,
                            'cracha': int(reg.id_colaborador),
                            'tipo_inconsistencia': classificacao,
                            'origem_deteccao': origem,
                            'confianca': confianca,
                            'justificativa': justificativa,
                            'antes': {'resumo_kits': resumo_orig, 'qtd_kits': int(reg.qtd_kits or 0)},
                            'depois': {
                                'resumo_kits': _reconstruir_resumo(eh_orfao, unicos_fuzzy),
                                'qtd_kits': max(1, len(unicos_fuzzy)),
                            },
                            'status_retirada': reg.status,
                        })

    for cracha, cards in mapa_por_cracha.items():
        orfaos = [c for c in cards if c['eh_orfao']]
        reais = [c for c in cards if not c['eh_orfao']]
        if not orfaos or not reais:
            continue

        nomes_reais = {
            item['nome_norm']: item['nome']
            for card in reais
            for item in card['itens']
            if item.get('nome_norm')
        }
        for card_orfao in orfaos:
            restantes = []
            absorvidos = []
            for item in card_orfao['itens']:
                if item['nome_norm'] in nomes_reais:
                    absorvidos.append(item['nome'])
                else:
                    restantes.append(item)

            if absorvidos:
                novo_resumo = _reconstruir_resumo(True, restantes)
                achados.append({
                    'chave': f'ORFAO:{card_orfao["tipo_publico"]}:{card_orfao["id_retirada"]}',
                    'tipo_publico': card_orfao['tipo_publico'],
                    'id_retirada': card_orfao['id_retirada'],
                    'codigo_retirada': card_orfao['codigo_retirada'],
                    'cracha': cracha,
                    'tipo_inconsistencia': 'CONFLITO_ORFAO_REAL',
                    'origem_deteccao': 'REGEX',
                    'confianca': 0.98,
                    'justificativa': f'Dependente(s) já presente(s) em cartão regular do mesmo crachá: {", ".join(absorvidos)}.',
                    'antes': {'resumo_kits': card_orfao['resumo_original'], 'qtd_kits': card_orfao['qtd_kits_original']},
                    'depois': {
                        'resumo_kits': novo_resumo,
                        'qtd_kits': len(restantes),
                        'status_sugerido': 'CANCELADO_DUPLICADO' if not restantes else card_orfao['status'],
                    },
                    'status_retirada': card_orfao['status'],
                })

    return {
        'total_achados': len(achados),
        'chamadas_ia': chamadas_ia,
        'achados': achados,
    }


def aplicar_sanitizacoes(
    correcoes: list[dict],
    aplicado_por: str,
) -> tuple[bool, str, dict, int]:
    if not correcoes:
        return False, 'Nenhuma correção selecionada.', {}, 400

    aplicados = 0
    ignorados = []

    with transacao_dtl('aplicar_sanitizacao_lote') as sessao:
        for corr in correcoes:
            tipo_pub = str(corr.get('tipo_publico') or 'Dependente').strip()
            id_ret = corr.get('id_retirada')
            depois = corr.get('depois') or {}

            ret_cls = RetiradaJovemAprendiz if tipo_pub == 'Jovem Aprendiz' else RetiradaDependente
            try:
                with ponto_salvamento(f'sanit_{tipo_pub}_{id_ret}'):
                    reg = sessao.query(ret_cls).filter_by(id_retirada=int(id_ret)).with_for_update().first()
                    if not reg:
                        raise ValueError('Registro de retirada não encontrado.')
                    if reg.status == 'ENTREGUE':
                        raise ValueError('Cartão já entregue não pode ser alterado pela sanitização.')

                    snapshot_anterior = {
                        'resumo_kits': reg.resumo_kits,
                        'qtd_kits': int(reg.qtd_kits or 0),
                        'status': reg.status,
                    }

                    novo_resumo = str(depois.get('resumo_kits') if depois.get('resumo_kits') is not None else reg.resumo_kits)
                    nova_qtd = int(depois.get('qtd_kits') if depois.get('qtd_kits') is not None else reg.qtd_kits)
                    novo_status = str(depois.get('status_sugerido') or reg.status).strip()

                    reg.resumo_kits = novo_resumo
                    reg.qtd_kits = max(0, nova_qtd)
                    reg.status = novo_status

                    snapshot_novo = {
                        'resumo_kits': reg.resumo_kits,
                        'qtd_kits': int(reg.qtd_kits or 0),
                        'status': reg.status,
                    }

                    sessao.add(AuditoriaSanitizacao(
                        tipo_publico=tipo_pub,
                        id_retirada=reg.id_retirada,
                        codigo_retirada=reg.codigo_retirada,
                        cracha=int(reg.id_colaborador),
                        tipo_inconsistencia=str(corr.get('tipo_inconsistencia') or 'CORRIGIR_TEXTO')[:40],
                        origem_deteccao=str(corr.get('origem_deteccao') or 'REGEX')[:20],
                        confianca=corr.get('confianca'),
                        justificativa=str(corr.get('justificativa') or '')[:1000],
                        snapshot_anterior_json=snapshot_anterior,
                        snapshot_novo_json=snapshot_novo,
                        aplicado_por=aplicado_por,
                        aplicado_em=_agora_utc(),
                    ))

                    sessao.add(LogAuditoriaInscricao(
                        cracha=int(reg.id_colaborador),
                        acao='SANITIZACAO_APLICADA',
                        detalhes=f'{tipo_pub} #{reg.id_retirada} ({corr.get("tipo_inconsistencia")}) por {aplicado_por}.',
                    ))
                    aplicados += 1
            except Exception as exc:
                ignorados.append({
                    'tipo_publico': tipo_pub,
                    'id_retirada': id_ret,
                    'motivo': str(exc),
                })

        if aplicados == 0:
            raise ValueError('Nenhuma correção pôde ser aplicada.')

    calibragem = recalibrar_estoque()
    return True, f'{aplicados} correção(ões) aplicada(s) e estoque recalibrado.', {
        'aplicados': aplicados,
        'ignorados': ignorados,
        'calibragem': calibragem,
    }, 200


def reverter_sanitizacao(
    id_auditoria: int,
    revertido_por: str,
    motivo_reversao: str,
) -> tuple[bool, dict, int]:
    if not motivo_reversao or len(motivo_reversao.strip()) < 5:
        return False, {'sucesso': False, 'mensagem': 'Informe o motivo da reversão (mínimo 5 caracteres).'}, 400

    with transacao_dtl('reverter_sanitizacao') as sessao:
        aud = sessao.query(AuditoriaSanitizacao).filter_by(id_auditoria=int(id_auditoria)).with_for_update().first()
        if not aud:
            return False, {'sucesso': False, 'mensagem': 'Registro de sanitização não encontrado.'}, 404
        if aud.revertido:
            return False, {'sucesso': False, 'mensagem': 'Esta sanitização já foi revertida.'}, 409

        ret_cls = RetiradaJovemAprendiz if aud.tipo_publico == 'Jovem Aprendiz' else RetiradaDependente
        reg = sessao.query(ret_cls).filter_by(id_retirada=aud.id_retirada).with_for_update().first()
        if not reg:
            return False, {'sucesso': False, 'mensagem': 'Registro de retirada não encontrado.'}, 404

        snap = dict(aud.snapshot_anterior_json or {})
        reg.resumo_kits = snap.get('resumo_kits', reg.resumo_kits)
        reg.qtd_kits = int(snap.get('qtd_kits', reg.qtd_kits))
        reg.status = snap.get('status', reg.status)

        aud.revertido = True
        aud.revertido_por = revertido_por
        aud.revertido_em = _agora_utc()
        aud.motivo_reversao = motivo_reversao.strip()

        sessao.add(LogAuditoriaInscricao(
            cracha=aud.cracha,
            acao='SANITIZACAO_REVERTIDA',
            detalhes=f'Auditoria #{aud.id_auditoria} revertida por {revertido_por}. Motivo: {motivo_reversao}.',
        ))

    calibragem = recalibrar_estoque()
    return True, {
        'sucesso': True,
        'mensagem': f'Sanitização #{id_auditoria} revertida e estoque recalibrado.',
        'calibragem': calibragem,
    }, 200


def listar_historico_sanitizacao(limite: int = 30) -> list[dict]:
    itens = (
        AuditoriaSanitizacao.query
        .order_by(AuditoriaSanitizacao.id_auditoria.desc())
        .limit(limite)
        .all()
    )
    return [i.to_dict() for i in itens]

def reverter_todas_sanitizacoes(
    revertido_por: str,
    motivo_reversao: str,
) -> tuple[bool, dict, int]:
    if not motivo_reversao or len(motivo_reversao.strip()) < 5:
        return False, {'sucesso': False, 'mensagem': 'Informe o motivo da reversão (mínimo 5 caracteres).'}, 400

    revertidos = 0
    falhas = []
    motivo_limpo = motivo_reversao.strip()

    with transacao_dtl('reverter_todas_sanitizacoes') as sessao:
        itens = (
            sessao.query(AuditoriaSanitizacao)
            .filter_by(revertido=False)
            .order_by(AuditoriaSanitizacao.id_auditoria.desc())
            .all()
        )
        if not itens:
            return False, {'sucesso': False, 'mensagem': 'Não há registros pendentes de reversão.'}, 409

        for aud in itens:
            try:
                with ponto_salvamento(f'undo_sanit_{aud.id_auditoria}'):
                    ret_cls = RetiradaJovemAprendiz if aud.tipo_publico == 'Jovem Aprendiz' else RetiradaDependente
                    reg = sessao.query(ret_cls).filter_by(id_retirada=aud.id_retirada).with_for_update().first()
                    if not reg:
                        raise ValueError('Registro de retirada não encontrado.')

                    snap = dict(aud.snapshot_anterior_json or {})
                    reg.resumo_kits = snap.get('resumo_kits', reg.resumo_kits)
                    reg.qtd_kits = int(snap.get('qtd_kits', reg.qtd_kits))
                    reg.status = snap.get('status', reg.status)

                    aud.revertido = True
                    aud.revertido_por = revertido_por
                    aud.revertido_em = _agora_utc()
                    aud.motivo_reversao = motivo_limpo

                    sessao.add(LogAuditoriaInscricao(
                        cracha=aud.cracha,
                        acao='SANITIZACAO_REVERTIDA',
                        detalhes=f'Auditoria #{aud.id_auditoria} revertida em lote por {revertido_por}. Motivo: {motivo_limpo}.',
                    ))
                    revertidos += 1
            except Exception as exc:
                falhas.append({
                    'id_auditoria': aud.id_auditoria,
                    'cracha': aud.cracha,
                    'motivo': str(exc),
                })

    calibragem = recalibrar_estoque()
    return True, {
        'sucesso': True,
        'mensagem': f'{revertidos} sanitização(ões) revertida(s) e estoque recalibrado.' + (f' ({len(falhas)} falha(s)).' if falhas else ''),
        'revertidos': revertidos,
        'falhas': falhas,
        'calibragem': calibragem,
    }, 200