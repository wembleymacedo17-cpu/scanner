from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import func, or_

from app.models import (
    db,
    Colaborador,
    EstoqueKit,
    InscricaoDependente,
    InscricaoJovemAprendiz,
    ItemReciclagemAuditoria,
    LogAuditoriaInscricao,
    LoteReciclagem,
    RetiradaDependente,
    RetiradaJovemAprendiz,
)
from app.services.campanha_config_service import obter_configuracao_campanha
from app.services.dtl_service import ponto_salvamento, transacao_dtl

SITUACOES_DESLIGAMENTO = ('DESLIGADO', 'APOSENTADORIA P/INVALIDEZ')
STATUS_INSCRICAO_ATIVOS = ('APROVADO_IA', 'APROVADO_RH', 'PENDENTE_RH')
STATUS_RETIRADA_NAO_RECICLAVEIS = ('ENTREGUE', 'CANCELADO_DESLIGADO')


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _calcular_sobra_livre(kit: EstoqueKit) -> int:
    saldo_balcao = max(0, (kit.quantidade_disponivel or 0) - (kit.quantidade_baixada or 0))
    return max(0, saldo_balcao - (kit.quantidade_reservada or 0))


def _buscar_colaboradores_desligados() -> dict[int, Colaborador]:
    desligados = Colaborador.query.filter(
        or_(
            func.upper(func.trim(func.coalesce(Colaborador.descricao_situacao, ''))).in_(SITUACOES_DESLIGAMENTO),
            Colaborador.data_demissao.isnot(None),
        )
    ).all()
    return {int(c.cracha): c for c in desligados}


def _listar_alternativas_com_sobra(escolaridade: str | None) -> list[dict]:
    consulta = EstoqueKit.query.filter_by(ativo=True)
    if escolaridade:
        consulta = consulta.filter(EstoqueKit.escolaridade == escolaridade)
    kits = consulta.order_by(EstoqueKit.codigo_kit.asc()).all()
    alternativas = []
    for k in kits:
        sobra = _calcular_sobra_livre(k)
        if sobra > 0:
            alternativas.append({'codigo_kit': k.codigo_kit, 'sobra_livre': sobra})
    return alternativas


def auditar_desligados_edital(id_edital: int | None = None) -> dict:
    config = obter_configuracao_campanha()
    edital_alvo = int(id_edital) if id_edital else config.id_edital_ativo
    mapa_desligados = _buscar_colaboradores_desligados()

    if not mapa_desligados:
        return {
            'id_edital': edital_alvo,
            'campanha_atual': config.campanha_atual,
            'total_candidatos': 0,
            'total_kits_para_liberar': 0,
            'liberacao_por_modelo': {},
            'candidatos': [],
        }

    crachas_desligados = list(mapa_desligados.keys())
    candidatos = []
    liberacao_por_modelo: Counter = Counter()

    for tipo_pub, insc_cls, ret_cls in (
        ('Dependente', InscricaoDependente, RetiradaDependente),
        ('Jovem Aprendiz', InscricaoJovemAprendiz, RetiradaJovemAprendiz),
    ):
        inscricoes = insc_cls.query.filter(
            insc_cls.id_edital == edital_alvo,
            insc_cls.id_colaborador.in_(crachas_desligados),
            insc_cls.status_validacao.in_(STATUS_INSCRICAO_ATIVOS),
        ).all()

        retiradas_por_cracha: dict[int, list] = {}
        retiradas = ret_cls.query.filter(
            ret_cls.id_edital == edital_alvo,
            ret_cls.id_colaborador.in_(crachas_desligados),
            ~ret_cls.status.in_(STATUS_RETIRADA_NAO_RECICLAVEIS),
        ).all()
        for r in retiradas:
            retiradas_por_cracha.setdefault(int(r.id_colaborador), []).append(r)

        insc_por_cracha: set[int] = set()
        for insc in inscricoes:
            cracha = int(insc.id_colaborador)
            insc_por_cracha.add(cracha)
            colab = mapa_desligados[cracha]
            lista_ret = retiradas_por_cracha.get(cracha) or []
            ret = lista_ret[0] if lista_ret else None

            nome_benef = insc.nome_jovem if tipo_pub == 'Jovem Aprendiz' else insc.nome_filho
            reservou = bool(insc.reservou_estoque)
            if reservou and insc.modelo_kit_escolhido:
                liberacao_por_modelo[insc.modelo_kit_escolhido] += 1

            candidatos.append({
                'chave': f'{tipo_pub}:{insc.id_inscricao}:{ret.id_retirada if ret else 0}',
                'tipo_publico': tipo_pub,
                'id_inscricao': insc.id_inscricao,
                'id_retirada': ret.id_retirada if ret else None,
                'codigo_retirada': ret.codigo_retirada if ret else None,
                'cracha': cracha,
                'nome_colaborador': colab.nome,
                'nome_beneficiario': nome_benef,
                'escolaridade': insc.escolaridade,
                'modelo_kit': insc.modelo_kit_escolhido,
                'status_validacao': insc.status_validacao,
                'status_retirada': ret.status if ret else 'SEM_RETIRADA',
                'reservou_estoque': reservou,
                'motivo_desligamento': colab.descricao_situacao or 'DESLIGADO',
                'data_demissao': colab.data_demissao.isoformat() if colab.data_demissao else None,
            })

        for cracha, lista_ret in retiradas_por_cracha.items():
            if cracha in insc_por_cracha:
                continue
            colab = mapa_desligados[cracha]
            for ret in lista_ret:
                candidatos.append({
                    'chave': f'{tipo_pub}:0:{ret.id_retirada}',
                    'tipo_publico': tipo_pub,
                    'id_inscricao': None,
                    'id_retirada': ret.id_retirada,
                    'codigo_retirada': ret.codigo_retirada,
                    'cracha': cracha,
                    'nome_colaborador': colab.nome,
                    'nome_beneficiario': colab.nome,
                    'escolaridade': None,
                    'modelo_kit': None,
                    'status_validacao': 'LEGADO',
                    'status_retirada': ret.status,
                    'reservou_estoque': False,
                    'motivo_desligamento': colab.descricao_situacao or 'DESLIGADO',
                    'data_demissao': colab.data_demissao.isoformat() if colab.data_demissao else None,
                })

    candidatos.sort(key=lambda c: (c['nome_colaborador'], c['cracha']))
    return {
        'id_edital': edital_alvo,
        'campanha_atual': config.campanha_atual,
        'total_candidatos': len(candidatos),
        'total_kits_para_liberar': sum(liberacao_por_modelo.values()),
        'liberacao_por_modelo': dict(sorted(liberacao_por_modelo.items())),
        'candidatos': candidatos,
    }


def executar_reciclagem_lote(
    selecionados: list[dict],
    executado_por: str,
    id_edital: int | None = None,
    observacao: str = '',
) -> tuple[bool, str, dict, int]:
    if not selecionados:
        return False, 'Selecione ao menos um registro para reciclar.', {}, 400

    config = obter_configuracao_campanha()
    edital_alvo = int(id_edital) if id_edital else config.id_edital_ativo
    mapa_desligados = _buscar_colaboradores_desligados()

    total_reciclados = 0
    total_kits_liberados = 0
    ignorados = []

    with transacao_dtl('reciclagem_desligados_lote') as sessao:
        lote = LoteReciclagem(
            id_edital=edital_alvo,
            executado_por=executado_por,
            executado_em=_agora_utc(),
            total_registros=0,
            total_kits_liberados=0,
            status='ATIVO',
            observacao=(observacao or '').strip() or None,
        )
        sessao.add(lote)
        sessao.flush()

        for sel in selecionados:
            tipo_pub = str(sel.get('tipo_publico') or 'Dependente').strip()
            id_insc = sel.get('id_inscricao')
            id_ret = sel.get('id_retirada')

            insc_cls = InscricaoJovemAprendiz if tipo_pub == 'Jovem Aprendiz' else InscricaoDependente
            ret_cls = RetiradaJovemAprendiz if tipo_pub == 'Jovem Aprendiz' else RetiradaDependente

            try:
                with ponto_salvamento(f'rec_{tipo_pub}_{id_insc}_{id_ret}'):
                    insc = None
                    ret = None

                    if id_insc:
                        insc = sessao.query(insc_cls).filter_by(id_inscricao=int(id_insc)).with_for_update().first()
                    if id_ret:
                        ret = sessao.query(ret_cls).filter_by(id_retirada=int(id_ret)).with_for_update().first()

                    if not insc and not ret:
                        raise ValueError('Registro não encontrado.')

                    cracha = int(insc.id_colaborador if insc else ret.id_colaborador)
                    colab = mapa_desligados.get(cracha) or db.session.get(Colaborador, cracha)

                    if ret and ret.status in STATUS_RETIRADA_NAO_RECICLAVEIS:
                        raise ValueError(f'Retirada já está com status {ret.status}.')
                    if insc and insc.status_validacao not in STATUS_INSCRICAO_ATIVOS:
                        raise ValueError(f'Inscrição já está com status {insc.status_validacao}.')

                    snapshot = {
                        'status_validacao_anterior': insc.status_validacao if insc else None,
                        'reservou_estoque_anterior': bool(insc.reservou_estoque) if insc else False,
                        'modelo_kit': insc.modelo_kit_escolhido if insc else None,
                        'escolaridade': insc.escolaridade if insc else None,
                        'retirada_status_anterior': ret.status if ret else None,
                        'resumo_kits': ret.resumo_kits if ret else None,
                    }

                    estornou = False
                    if insc:
                        if insc.reservou_estoque and insc.modelo_kit_escolhido:
                            kit = sessao.query(EstoqueKit).filter(
                                func.lower(EstoqueKit.codigo_kit) == insc.modelo_kit_escolhido.strip().lower()
                            ).with_for_update().first()
                            if kit:
                                kit.quantidade_reservada = max(0, (kit.quantidade_reservada or 0) - 1)
                                estornou = True
                                total_kits_liberados += 1
                        insc.status_validacao = 'RECICLADO_DESLIGADO'
                        insc.reservou_estoque = False

                    if ret:
                        ret.status = 'CANCELADO_DESLIGADO'

                    snapshot['estornou_reserva'] = estornou

                    sessao.add(ItemReciclagemAuditoria(
                        id_lote=lote.id_lote,
                        tipo_publico=tipo_pub,
                        id_inscricao=insc.id_inscricao if insc else None,
                        id_retirada=ret.id_retirada if ret else None,
                        codigo_retirada=ret.codigo_retirada if ret else None,
                        cracha=cracha,
                        nome_colaborador=colab.nome if colab else f'Crachá {cracha}',
                        motivo_desligamento=colab.descricao_situacao if colab else 'DESLIGADO',
                        data_demissao=colab.data_demissao if colab else None,
                        snapshot_anterior_json=snapshot,
                        revertido=False,
                    ))

                    sessao.add(LogAuditoriaInscricao(
                        id_edital=edital_alvo,
                        cracha=cracha,
                        acao='RECICLAGEM_DESLIGADO',
                        detalhes=f'Lote #{lote.id_lote} ({tipo_pub}) por {executado_por}. Estorno={estornou}.',
                    ))
                    total_reciclados += 1
            except Exception as exc:
                ignorados.append({
                    'tipo_publico': tipo_pub,
                    'id_inscricao': id_insc,
                    'id_retirada': id_ret,
                    'motivo': str(exc),
                })

        lote.total_registros = total_reciclados
        lote.total_kits_liberados = total_kits_liberados
        if total_reciclados == 0:
            raise ValueError('Nenhum registro selecionado pôde ser reciclado.')

        resumo = {
            'lote': lote.to_dict(),
            'total_reciclados': total_reciclados,
            'total_kits_liberados': total_kits_liberados,
            'ignorados': ignorados,
        }

    return True, f'Reciclagem concluída: {total_reciclados} registro(s) reciclado(s) e {total_kits_liberados} kit(s) liberado(s).', resumo, 200


def _atualizar_status_lote(sessao, id_lote: int) -> None:
    lote = sessao.get(LoteReciclagem, id_lote)
    if not lote:
        return
    total = sessao.query(ItemReciclagemAuditoria).filter_by(id_lote=id_lote).count()
    revertidos = sessao.query(ItemReciclagemAuditoria).filter_by(id_lote=id_lote, revertido=True).count()
    if revertidos == 0:
        lote.status = 'ATIVO'
    elif revertidos < total:
        lote.status = 'REVERTIDO_PARCIAL'
    else:
        lote.status = 'REVERTIDO_TOTAL'


def _reverter_item_na_sessao(
    sessao,
    item: ItemReciclagemAuditoria,
    revertido_por: str,
    motivo_reversao: str,
    modelo_substituto: str | None = None,
) -> tuple[bool, dict, int]:
    if item.revertido:
        return False, {'sucesso': False, 'mensagem': 'Este item já foi revertido anteriormente.'}, 409

    snapshot = dict(item.snapshot_anterior_json or {})
    insc_cls = InscricaoJovemAprendiz if item.tipo_publico == 'Jovem Aprendiz' else InscricaoDependente
    ret_cls = RetiradaJovemAprendiz if item.tipo_publico == 'Jovem Aprendiz' else RetiradaDependente

    insc = sessao.query(insc_cls).filter_by(id_inscricao=item.id_inscricao).with_for_update().first() if item.id_inscricao else None
    ret = sessao.query(ret_cls).filter_by(id_retirada=item.id_retirada).with_for_update().first() if item.id_retirada else None

    re_reservou = False
    modelo_final = (modelo_substituto or snapshot.get('modelo_kit') or '').strip()

    if insc and snapshot.get('estornou_reserva') and modelo_final:
        kit = sessao.query(EstoqueKit).filter(
            func.lower(EstoqueKit.codigo_kit) == modelo_final.lower(),
            EstoqueKit.ativo.is_(True),
        ).with_for_update().first()
        sobra = _calcular_sobra_livre(kit) if kit else 0
        if not kit or sobra <= 0:
            alternativas = _listar_alternativas_com_sobra(snapshot.get('escolaridade'))
            return False, {
                'sucesso': False,
                'esgotado': True,
                'modelo_esgotado': modelo_final,
                'modelos_alternativos': alternativas,
                'mensagem': f'O modelo "{modelo_final}" não possui mais sobra livre para restaurar a reserva. Selecione um modelo substituto.',
            }, 409

        kit.quantidade_reservada = int(kit.quantidade_reservada or 0) + 1
        insc.modelo_kit_escolhido = kit.codigo_kit
        modelo_final = kit.codigo_kit
        re_reservou = True

    if insc:
        insc.status_validacao = snapshot.get('status_validacao_anterior') or 'APROVADO_RH'
        insc.reservou_estoque = re_reservou

    if ret:
        ret.status = snapshot.get('retirada_status_anterior') or 'PENDENTE'

    item.revertido = True
    item.revertido_por = revertido_por
    item.revertido_em = _agora_utc()
    item.motivo_reversao = (motivo_reversao or '').strip()

    _atualizar_status_lote(sessao, item.id_lote)

    sessao.add(LogAuditoriaInscricao(
        cracha=item.cracha,
        acao='REVERSAO_RECICLAGEM',
        detalhes=f'Item #{item.id_item} (Lote #{item.id_lote}) revertido por {revertido_por}. Motivo: {motivo_reversao}. Modelo={modelo_final or "N/A"}.',
    ))

    return True, {
        'sucesso': True,
        'mensagem': f'Reciclagem revertida com sucesso para {item.nome_colaborador}.',
        're_reservou': re_reservou,
        'modelo_final': modelo_final or None,
    }, 200


def reverter_item_reciclagem(
    id_item: int,
    revertido_por: str,
    motivo_reversao: str,
    modelo_substituto: str | None = None,
) -> tuple[bool, dict, int]:
    if not motivo_reversao or len(motivo_reversao.strip()) < 5:
        return False, {'sucesso': False, 'mensagem': 'Informe o motivo da reversão (mínimo 5 caracteres).'}, 400

    with transacao_dtl('reverter_item_reciclagem') as sessao:
        item = sessao.query(ItemReciclagemAuditoria).filter_by(id_item=int(id_item)).with_for_update().first()
        if not item:
            return False, {'sucesso': False, 'mensagem': 'Registro de auditoria não encontrado.'}, 404
        ok, payload, status_http = _reverter_item_na_sessao(sessao, item, revertido_por, motivo_reversao, modelo_substituto)
        if not ok:
            sessao.rollback()
            return False, payload, status_http
        return True, payload, status_http


def reverter_lote_reciclagem(
    id_lote: int,
    revertido_por: str,
    motivo_reversao: str,
) -> tuple[bool, dict, int]:
    if not motivo_reversao or len(motivo_reversao.strip()) < 5:
        return False, {'sucesso': False, 'mensagem': 'Informe o motivo da reversão (mínimo 5 caracteres).'}, 400

    revertidos = 0
    falhas = []

    with transacao_dtl('reverter_lote_reciclagem') as sessao:
        lote = sessao.get(LoteReciclagem, int(id_lote))
        if not lote:
            return False, {'sucesso': False, 'mensagem': 'Lote não encontrado.'}, 404

        itens = (
            sessao.query(ItemReciclagemAuditoria)
            .filter_by(id_lote=int(id_lote), revertido=False)
            .order_by(ItemReciclagemAuditoria.id_item.asc())
            .all()
        )
        if not itens:
            return False, {'sucesso': False, 'mensagem': 'Todos os itens deste lote já foram revertidos.'}, 409

        for item in itens:
            try:
                with ponto_salvamento(f'undo_item_{item.id_item}'):
                    ok, payload, _ = _reverter_item_na_sessao(sessao, item, revertido_por, motivo_reversao)
                    if not ok:
                        raise ValueError(payload.get('mensagem') or 'Não foi possível reverter o item.')
                    revertidos += 1
            except Exception as exc:
                falhas.append({
                    'id_item': item.id_item,
                    'cracha': item.cracha,
                    'nome_colaborador': item.nome_colaborador,
                    'motivo': str(exc),
                })

        _atualizar_status_lote(sessao, int(id_lote))

        return True, {
            'sucesso': True,
            'mensagem': f'Reversão do lote #{id_lote}: {revertidos} item(ns) restaurado(s), {len(falhas)} pendente(s).',
            'revertidos': revertidos,
            'falhas': falhas,
        }, 200


def listar_lotes_reciclagem(limite: int = 20) -> list[dict]:
    lotes = LoteReciclagem.query.order_by(LoteReciclagem.id_lote.desc()).limit(limite).all()
    return [l.to_dict() for l in lotes]


def listar_itens_lote(id_lote: int) -> list[dict]:
    itens = (
        ItemReciclagemAuditoria.query
        .filter_by(id_lote=int(id_lote))
        .order_by(ItemReciclagemAuditoria.id_item.asc())
        .all()
    )
    return [i.to_dict() for i in itens]