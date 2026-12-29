from datetime import datetime, timezone
from app.models import (
    db,
    Edital,
    ConfiguracaoCampanha,
    EstoqueKit,
    RetiradaDependente,
    RetiradaJovemAprendiz,
    LogAuditoriaInscricao,
)


def obter_configuracao_campanha() -> ConfiguracaoCampanha:
    config = db.session.get(ConfiguracaoCampanha, 1)
    if config is not None:
        return config

    edital_padrao = Edital.query.filter_by(status='ATIVO').order_by(Edital.id_edital.desc()).first()
    if edital_padrao is None:
        edital_padrao = Edital(
            codigo='2026_ETAPA_3',
            nome='Kit Escolar 2026 — Etapa 3 (Remanescentes)',
            ciclo_ano=2026,
            ano_escolar_referencia='2027',
            status='ATIVO',
            criado_por='sistema',
        )
        db.session.add(edital_padrao)
        db.session.flush()

    config = ConfiguracaoCampanha(
        id=1,
        id_edital_ativo=edital_padrao.id_edital,
        ciclo_ano=edital_padrao.ciclo_ano,
        campanha_atual=edital_padrao.codigo,
        ano_escolar_referencia=edital_padrao.ano_escolar_referencia,
        inscricoes_abertas=False,
        controlar_estoque_inscricao=True,
        usar_ia_automatica=True,
        atualizado_por='sistema',
    )
    db.session.add(config)
    db.session.commit()
    return config


def listar_editais() -> list[dict]:
    editais = Edital.query.order_by(Edital.id_edital.desc()).all()
    return [e.to_dict() for e in editais]


def criar_edital(
    codigo: str,
    nome: str,
    ciclo_ano: int,
    ano_escolar_referencia: str,
    descricao: str = '',
    ativar_imediatamente: bool = False,
    criado_por: str = 'admin',
) -> Edital:
    codigo_limpo = str(codigo or '').strip().upper().replace(' ', '_')
    nome_limpo = str(nome or '').strip()

    if not codigo_limpo or not nome_limpo:
        raise ValueError('Código e nome do edital são obrigatórios.')

    if Edital.query.filter_by(codigo=codigo_limpo).first() is not None:
        raise ValueError(f'Já existe um edital com o código "{codigo_limpo}".')

    try:
        edital = Edital(
            codigo=codigo_limpo,
            nome=nome_limpo,
            ciclo_ano=int(ciclo_ano),
            ano_escolar_referencia=str(ano_escolar_referencia or ciclo_ano + 1).strip(),
            descricao=(descricao or '').strip() or None,
            status='RASCUNHO',
            criado_por=criado_por,
        )
        db.session.add(edital)
        db.session.flush()

        if ativar_imediatamente:
            _ativar_edital_em_transacao(edital, criado_por)

        db.session.commit()
        return edital
    except Exception:
        db.session.rollback()
        raise


def _ativar_edital_em_transacao(edital: Edital, usuario_nome: str):
    config = obter_configuracao_campanha()
    if config.id_edital_ativo and config.id_edital_ativo != edital.id_edital:
        anterior = db.session.get(Edital, config.id_edital_ativo)
        if anterior and anterior.status == 'ATIVO':
            anterior.status = 'ENCERRADO'
            anterior.data_fechamento = datetime.now(timezone.utc)

    edital.status = 'ATIVO'
    if not edital.data_abertura:
        edital.data_abertura = datetime.now(timezone.utc)

    config.id_edital_ativo = edital.id_edital
    config.ciclo_ano = edital.ciclo_ano
    config.campanha_atual = edital.codigo
    config.ano_escolar_referencia = edital.ano_escolar_referencia
    config.atualizado_por = usuario_nome

    db.session.add(LogAuditoriaInscricao(
        id_edital=edital.id_edital,
        acao='TROCA_EDITAL_ATIVO',
        detalhes=f'Edital ativo alterado para {edital.codigo} por {usuario_nome}.',
    ))


def ativar_edital(id_edital: int, usuario_nome: str = 'admin') -> ConfiguracaoCampanha:
    edital = db.session.get(Edital, int(id_edital))
    if edital is None:
        raise ValueError('Edital não encontrado.')

    try:
        _ativar_edital_em_transacao(edital, usuario_nome)
        db.session.commit()
        return obter_configuracao_campanha()
    except Exception:
        db.session.rollback()
        raise


def atualizar_configuracao_campanha(dados: dict, usuario_nome: str = 'admin') -> ConfiguracaoCampanha:
    from app.models import LogAuditoriaInscricao

    config = obter_configuracao_campanha()

    if 'inscricoes_abertas' in dados:
        config.inscricoes_abertas = bool(dados['inscricoes_abertas'])
    if 'controlar_estoque_inscricao' in dados:
        config.controlar_estoque_inscricao = bool(dados['controlar_estoque_inscricao'])
    if 'usar_ia_automatica' in dados:
        config.usar_ia_automatica = bool(dados['usar_ia_automatica'])
    if 'permitir_inscricao_medicos' in dados:
        config.permitir_inscricao_medicos = bool(dados['permitir_inscricao_medicos'])
    if 'mensagem_fechamento' in dados:
        config.mensagem_fechamento = (dados['mensagem_fechamento'] or '').strip() or None
    if 'ano_escolar_referencia' in dados and dados['ano_escolar_referencia']:
        config.ano_escolar_referencia = str(dados['ano_escolar_referencia']).strip()

    config.atualizado_por = usuario_nome
    config.atualizado_em = datetime.now(timezone.utc)

    db.session.add(LogAuditoriaInscricao(
        id_edital=config.id_edital_ativo,
        cracha=None,
        ip_origem=None,
        acao='TOGGLE_CAMPANHA',
        detalhes=(
            f"inscricoes_abertas={config.inscricoes_abertas}, "
            f"controlar_estoque={config.controlar_estoque_inscricao}, "
            f"usar_ia={config.usar_ia_automatica}, "
            f"permitir_medicos={config.permitir_inscricao_medicos}"
        ),
    ))
    db.session.commit()
    return config


def obter_resumo_pre_virada() -> dict:
    estoques = EstoqueKit.query.filter_by(ativo=True).all()
    modelos_com_sobra = 0
    total_sobra_livre = 0

    for item in estoques:
        saldo_balcao = max(0, (item.quantidade_disponivel or 0) - (item.quantidade_baixada or 0))
        sobra_livre = max(0, saldo_balcao - (item.quantidade_reservada or 0))
        if sobra_livre > 0:
            modelos_com_sobra += 1
            total_sobra_livre += sobra_livre

    pendentes_dep = RetiradaDependente.query.filter(
        RetiradaDependente.status.in_(['PENDENTE', 'ENTREGA PARCIAL'])
    ).count()
    pendentes_ja = RetiradaJovemAprendiz.query.filter(
        RetiradaJovemAprendiz.status.in_(['PENDENTE', 'ENTREGA PARCIAL'])
    ).count()

    return {
        'modelos_com_sobra': modelos_com_sobra,
        'total_sobra_livre': total_sobra_livre,
        'retiradas_pendentes': pendentes_dep + pendentes_ja,
    }