import re
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone

from app.models import (
    Colaborador,
    EstoqueKit,
    InscricaoDependente,
    InscricaoJovemAprendiz,
    LogAuditoriaInscricao,
    RetiradaDependente,
    RetiradaJovemAprendiz,
    db,
)
from app.services.campanha_config_service import obter_configuracao_campanha

SITUACOES_INVALIDAS = {'DESLIGADO', 'APOSENTADORIA P/INVALIDEZ'}
CARGOS_REJEITADOS = {'0', '00'}
CARGOS_JOVEM_APRENDIZ = {600, 601, 602, 5001}

CARGOS_REJEITADO_LEGADO = {
    '1013', '11', '1159', '1161', '12', '125', '135', '137', '156', '157',
    '158', '161', '162', '171', '172', '173', '174', '175', '176', '177',
    '178', '179', '180', '181', '182', '184', '194', '244', '245', '246',
    '247', '248', '249', '251', '257', '258', '259', '260', '261', '262',
    '263', '264', '265', '267', '269', '270', '271', '273', '274', '279',
    '280', '282', '283', '286', '287', '288', '291', '294', '295', '297',
    '298', '300', '301', '307', '308', '309', '310', '311', '312', '313',
    '314', '316', '317', '319', '322', '323', '326', '348', '349', '359',
    '453', '48', '49', '497', '499', '50', '51', '518', '519', '52',
    '520', '53', '530', '54', '55', '56', '57', '66', '666', '789',
    '799', '8020', '8026', '807', '808', '809', '823', '837', '840', '857',
    '858', '875', '9000', '9042', '910', '921', '933', '935', '936', '940',
    '943', '944', '945', '948', '953', '954', '955', '956', '957', '958',
    '959', '960', '961', '962', '963', '964', '965', '968', '975', '976',
    '977', '978', '979', '980', '981', '982', '983', '984', '985', '987',
    '988', '989', '993', '994', '995', '996', '997', '998',
}




LIMITE_FALHAS_AUTH = 5
JANELA_BLOQUEIO_MINUTOS = 5

CATALOGO_PADRAO_POR_ESCOLARIDADE = {
    'Educação Infantil': ['Abelha', 'Borboleta', 'Cachorro', 'Dinossauro', 'Unicornio'],
    'Ensino Fundamental I': [f'EFI-{i}' for i in range(1, 12)],
    'Ensino Fundamental II': [f'EFII-{i}' for i in range(1, 17)],
    'Ensino Médio': [f'EM-{i}' for i in range(1, 14)],
}


def padronizar_texto(texto: str) -> str:
    valor = str(texto or '').strip().upper()
    valor = unicodedata.normalize('NFKD', valor)
    valor = ''.join(c for c in valor if not unicodedata.combining(c))
    valor = re.sub(r'[^A-Z\s]', '', valor)
    valor = re.sub(r'\s+', ' ', valor)
    return valor.strip()


def normalizar_cpf(cpf: str) -> str:
    digitos = re.sub(r'\D', '', str(cpf or ''))
    if len(digitos) != 11:
        return ''
    return digitos


def normalizar_cracha(cracha) -> int | None:
    digitos = re.sub(r'\D', '', str(cracha or ''))
    if not digitos:
        return None
    return int(digitos)


def parse_data_nascimento(valor) -> date | None:
    if isinstance(valor, date) and not isinstance(valor, datetime):
        return valor
    if isinstance(valor, datetime):
        return valor.date()
    texto = str(valor or '').strip()
    for fmt in ('%d/%m/%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(texto, fmt).date()
        except ValueError:
            continue
    return None


def registrar_log_inscricao(
    acao: str,
    detalhes: str = '',
    cracha: int | None = None,
    ip_origem: str | None = None,
    id_edital: int | None = None,
):
    if id_edital is None:
        config = obter_configuracao_campanha()
        id_edital = config.id_edital_ativo

    db.session.add(LogAuditoriaInscricao(
        id_edital=id_edital,
        cracha=cracha,
        ip_origem=(ip_origem or '')[:50] or None,
        acao=acao,
        detalhes=detalhes,
    ))


def conta_auth_bloqueada(cracha: int) -> bool:
    limite = datetime.now(timezone.utc) - timedelta(minutes=JANELA_BLOQUEIO_MINUTOS)
    falhas = LogAuditoriaInscricao.query.filter(
        LogAuditoriaInscricao.cracha == cracha,
        LogAuditoriaInscricao.acao == 'FALHA_AUTH',
        LogAuditoriaInscricao.criado_em >= limite,
    ).count()
    return falhas >= LIMITE_FALHAS_AUTH


def autenticar_colaborador_triplo(cracha_raw, cpf_raw, data_nasc_raw, ip_origem: str | None = None) -> tuple[bool, str, dict | None]:
    config = obter_configuracao_campanha()
    if not config.inscricoes_abertas:
        msg = config.mensagem_fechamento or 'As inscrições estão fechadas no momento.'
        return False, msg, None

    cracha = normalizar_cracha(cracha_raw)
    cpf = normalizar_cpf(cpf_raw)
    data_nasc = parse_data_nascimento(data_nasc_raw)

    if cracha is None:
        return False, 'Informe um número de crachá válido.', None
    if not cpf:
        return False, 'Informe um CPF válido com 11 dígitos.', None
    if data_nasc is None:
        return False, 'Informe uma data de nascimento válida (DD/MM/AAAA).', None

    if conta_auth_bloqueada(cracha):
        return (
            False,
            f'Acesso temporariamente bloqueado por segurança. Aguarde {JANELA_BLOQUEIO_MINUTOS} minutos.',
            None,
        )

    colaborador = db.session.get(Colaborador, cracha)
    if colaborador is None:
        registrar_log_inscricao('FALHA_AUTH', 'Crachá não encontrado.', cracha=cracha, ip_origem=ip_origem, id_edital=config.id_edital_ativo)
        db.session.commit()
        return False, 'Dados não encontrados. Confira crachá, CPF e data de nascimento.', None

    cpf_banco = normalizar_cpf(colaborador.cpf or '')
    if cpf_banco != cpf or colaborador.data_nascimento != data_nasc:
        registrar_log_inscricao('FALHA_AUTH', 'CPF ou data de nascimento divergente.', cracha=cracha, ip_origem=ip_origem, id_edital=config.id_edital_ativo)
        db.session.commit()
        return False, 'Dados não conferem. Verifique crachá, CPF e data de nascimento.', None

    situacao = str(colaborador.descricao_situacao or '').strip().upper()
    if situacao in SITUACOES_INVALIDAS or colaborador.data_demissao is not None:
        motivo = colaborador.descricao_situacao or 'DESLIGADO'
        registrar_log_inscricao(
            'FALHA_AUTH',
            f'Tentativa de acesso de colaborador não elegível ({motivo}).',
            cracha=cracha,
            ip_origem=ip_origem,
            id_edital=config.id_edital_ativo,
        )
        db.session.commit()
        return False, f'Colaborador não elegível ({motivo}).', None

    if str(colaborador.id_cargo or '') in CARGOS_REJEITADOS:
        return False, 'Seu cargo não está elegível para este benefício.', None

    is_jovem = int(colaborador.id_cargo or -1) in CARGOS_JOVEM_APRENDIZ
    if is_jovem and verificar_duplicidade_jovem_aprendiz(cracha, config.ciclo_ano):
        return False, f'Já existe uma inscrição ativa para este Jovem Aprendiz no ciclo {config.ciclo_ano}.', None

    registrar_log_inscricao('AUTH_SUCESSO', 'Validação tripla concluída.', cracha=cracha, ip_origem=ip_origem, id_edital=config.id_edital_ativo)
    db.session.commit()

    payload = colaborador.to_dict()
    payload['is_jovem_aprendiz'] = is_jovem
    payload['tipo_publico'] = 'Jovem Aprendiz' if is_jovem else 'Dependente'
    payload['ciclo_ano'] = config.ciclo_ano
    payload['campanha_atual'] = config.campanha_atual
    payload['ano_escolar_referencia'] = config.ano_escolar_referencia
    payload['controlar_estoque_inscricao'] = config.controlar_estoque_inscricao
    return True, 'Identificação confirmada.', payload


def verificar_duplicidade_dependente(nome_filho: str, data_nascimento: date, ciclo_ano: int) -> bool:
    nome_norm = padronizar_texto(nome_filho)
    existente = InscricaoDependente.query.filter(
        InscricaoDependente.ciclo_ano == int(ciclo_ano),
        InscricaoDependente.nome_filho == nome_norm,
        InscricaoDependente.data_nascimento == data_nascimento,
        InscricaoDependente.status_validacao != 'REPROVADO_RH',
    ).first()
    return existente is not None


def verificar_duplicidade_jovem_aprendiz(cracha: int, ciclo_ano: int) -> bool:
    existente = InscricaoJovemAprendiz.query.filter(
        InscricaoJovemAprendiz.ciclo_ano == int(ciclo_ano),
        InscricaoJovemAprendiz.id_colaborador == int(cracha),
        InscricaoJovemAprendiz.status_validacao != 'REPROVADO_RH',
    ).first()
    return existente is not None


def _calcular_sobra_livre(item_estoque: EstoqueKit) -> int:
    saldo_balcao = max(0, (item_estoque.quantidade_disponivel or 0) - (item_estoque.quantidade_baixada or 0))
    return max(0, saldo_balcao - (item_estoque.quantidade_reservada or 0))


def listar_modelos_por_escolaridade(escolaridade: str) -> dict:
    config = obter_configuracao_campanha()
    modelos_base = CATALOGO_PADRAO_POR_ESCOLARIDADE.get(escolaridade, [])

    if not config.controlar_estoque_inscricao:
        return {
            'modo_estoque': False,
            'modelos': [{'codigo_kit': m, 'sobra_livre': None} for m in modelos_base],
        }

    estoques = EstoqueKit.query.filter_by(ativo=True).all()
    mapa_estoque = {e.codigo_kit: _calcular_sobra_livre(e) for e in estoques}

    disponiveis = []
    for codigo in modelos_base:
        sobra = mapa_estoque.get(codigo, 0)
        if sobra > 0:
            disponiveis.append({'codigo_kit': codigo, 'sobra_livre': sobra})

    return {
        'modo_estoque': True,
        'modelos': disponiveis,
    }


def _reservar_unidade_se_necessario(modelo_kit: str, controlar_estoque: bool) -> tuple[bool, str]:
    if not controlar_estoque:
        return False, ''

    estoque = (
        EstoqueKit.query
        .filter_by(codigo_kit=modelo_kit, ativo=True)
        .with_for_update()
        .first()
    )
    if estoque is None:
        return False, f'O modelo {modelo_kit} não está ativo no estoque.'

    sobra = _calcular_sobra_livre(estoque)
    if sobra <= 0:
        return False, f'O modelo {modelo_kit} esgotou. Escolha outro modelo disponível.'

    estoque.quantidade_reservada = (estoque.quantidade_reservada or 0) + 1
    return True, ''


def _criar_retirada_dependente(colaborador: Colaborador, inscricoes_aprovadas: list[InscricaoDependente], email: str, telefone: str, id_edital: int, campanha: str) -> RetiradaDependente:
    resumo = ' | '.join(
        f'{i.nome_filho} - {i.escolaridade} - {i.modelo_kit_escolhido}'
        for i in inscricoes_aprovadas
    )
    nova_retirada = RetiradaDependente(
        codigo_retirada=str(uuid.uuid4()),
        id_colaborador=colaborador.cracha,
        id_edital=id_edital,
        origem_campanha=campanha,
        cpf=normalizar_cpf(colaborador.cpf or ''),
        nome_colaborador=colaborador.nome,
        titulo_cargo=colaborador.titulo_reduzido_cargo,
        titulo_centro_custo=colaborador.titulo_centro_custo,
        nome_filial=colaborador.nome_filial,
        email=email,
        telefone=telefone,
        qtd_kits=len(inscricoes_aprovadas),
        resumo_kits=resumo,
        status='PENDENTE',
        data_geracao=datetime.now().strftime('%d/%m/%Y %H:%M'),
    )
    db.session.add(nova_retirada)
    return nova_retirada


def _criar_retirada_jovem(colaborador: Colaborador, inscricao: InscricaoJovemAprendiz, email: str, telefone: str, id_edital: int, campanha: str) -> RetiradaJovemAprendiz:
    resumo = f'{inscricao.nome_jovem} - {inscricao.escolaridade} - {inscricao.modelo_kit_escolhido}'
    nova_retirada = RetiradaJovemAprendiz(
        codigo_retirada=str(uuid.uuid4()),
        id_colaborador=colaborador.cracha,
        id_edital=id_edital,
        origem_campanha=campanha,
        cpf=normalizar_cpf(colaborador.cpf or ''),
        titulo_cargo=colaborador.titulo_reduzido_cargo,
        titulo_centro_custo=colaborador.titulo_centro_custo,
        nome_filial=colaborador.nome_filial,
        email=email,
        telefone=telefone,
        qtd_kits=1,
        resumo_kits=resumo,
        status='PENDENTE',
        data_geracao=datetime.now().strftime('%d/%m/%Y %H:%M'),
    )
    db.session.add(nova_retirada)
    return nova_retirada


def verificar_alerta_idade_infantil(data_nasc, ano_referencia: int | str | None = None) -> tuple[bool, str]:
    if data_nasc is None:
        return False, ''
    try:
        ano_ref = int(ano_referencia) if ano_referencia else date.today().year + 1
    except (TypeError, ValueError):
        ano_ref = date.today().year + 1

    idade_ref = ano_ref - data_nasc.year
    if idade_ref >= 7:
        return (
            True,
            f'Atenção: pela data de nascimento informada, a criança terá cerca de {idade_ref} anos em {ano_ref}, acima da faixa habitual da Educação Infantil. Confira a matrícula com cuidado na entrega.',
        )
    return False, ''

def registrar_inscricao_dependentes(
    cracha: int,
    email: str,
    telefone: str,
    itens: list[dict],
    ip_origem: str | None = None,
) -> tuple[bool, str, dict]:
    config = obter_configuracao_campanha()
    if not config.inscricoes_abertas:
        return False, 'As inscrições estão fechadas no momento.', {}

    colaborador = db.session.get(Colaborador, int(cracha))
    if colaborador is None:
        return False, 'Colaborador não encontrado.', {}

    situacao = str(colaborador.descricao_situacao or '').strip().upper()
    if situacao in SITUACOES_INVALIDAS or colaborador.data_demissao is not None:
        motivo = colaborador.descricao_situacao or 'DESLIGADO'
        return False, f'Colaborador não elegível ({motivo}).', {}

    if not itens:
        return False, 'Adicione pelo menos um dependente.', {}

    try:
        aprovadas = []
        pendentes_rh = []
        alertas_idade = []

        for item in itens:
            nome_filho = padronizar_texto(item.get('nome_filho', ''))
            data_nasc = parse_data_nascimento(item.get('data_nascimento'))
            modelo_kit = str(item.get('modelo_kit_escolhido', '')).strip()
            status_validacao = str(item.get('status_validacao', 'PENDENTE_RH')).upper()
            fluxo_doc = str(item.get('fluxo_documento', 'A1')).strip()
            escolaridade = str(item.get('escolaridade', '')).strip()

            eh_transicao_creche = (
                fluxo_doc.upper().startswith('D1')
                or str(item.get('condicao_especial') or '').upper() == 'CRECHE_SEM_MATRICULA'
            )

            if not nome_filho or data_nasc is None or not modelo_kit:
                db.session.rollback()
                return False, 'Dados obrigatórios do dependente ausentes.', {}

            aceite_termo_creche = bool(item.get('aceite_termo_creche', False))
            condicao_especial = None
            exige_comprovante_balcao = False
            motivo_ia = item.get('motivo_ia')

            if eh_transicao_creche:
                if not aceite_termo_creche:
                    db.session.rollback()
                    return (
                        False,
                        f'Confirme o termo de compromisso para apresentar a matrícula de {nome_filho} no dia da entrega.',
                        {},
                    )
                escolaridade = 'Educação Infantil'
                condicao_especial = 'CRECHE_SEM_MATRICULA'
                exige_comprovante_balcao = True

                tem_alerta_idade, msg_alerta = verificar_alerta_idade_infantil(
                    data_nasc,
                    config.ano_escolar_referencia,
                )
                if tem_alerta_idade:
                    alertas_idade.append({'nome_filho': nome_filho, 'alerta': msg_alerta})
                    motivo_ia = f'{motivo_ia} | {msg_alerta}'.strip(' |') if motivo_ia else msg_alerta

            if verificar_duplicidade_dependente(nome_filho, data_nasc, config.ciclo_ano):
                db.session.rollback()
                return False, f'O dependente {nome_filho} já possui inscrição ativa neste ciclo ({config.ciclo_ano}).', {}

            reservou = False
            if status_validacao == 'APROVADO_IA':
                reservou, erro_reserva = _reservar_unidade_se_necessario(
                    modelo_kit,
                    config.controlar_estoque_inscricao,
                )
                if erro_reserva:
                    db.session.rollback()
                    return False, erro_reserva, {}
            else:
                status_validacao = 'PENDENTE_RH'

            registro = InscricaoDependente(
                id_edital=config.id_edital_ativo,
                id_colaborador=colaborador.cracha,
                ciclo_ano=config.ciclo_ano,
                campanha=config.campanha_atual,
                nome_filho=nome_filho,
                data_nascimento=data_nasc,
                genero=str(item.get('genero', '')).strip(),
                escolaridade=escolaridade,
                ano_escola=str(item.get('ano_escola', '')).strip(),
                email=email,
                telefone=telefone,
                fluxo_documento=fluxo_doc,
                modelo_kit_escolhido=modelo_kit,
                reservou_estoque=reservou,
                status_validacao=status_validacao,
                motivo_ia=motivo_ia,
                urls_documentos_s3=item.get('urls_documentos_s3') or [],
                tentativas_validacao=int(item.get('tentativas_validacao') or 1),
                aceite_ia=bool(item.get('aceite_ia', False)),
                aceite_lgpd=bool(item.get('aceite_lgpd', False)),
                aceite_variacao_kit=bool(item.get('aceite_variacao_kit', False)),
                condicao_especial=condicao_especial,
                exige_comprovante_balcao=exige_comprovante_balcao,
                aceite_termo_creche=aceite_termo_creche,
            )
            db.session.add(registro)
            db.session.flush()

            if status_validacao == 'APROVADO_IA':
                aprovadas.append(registro)
                if reservou:
                    registrar_log_inscricao(
                        'RESERVA_SOBRA',
                        f'Dependente {nome_filho} reservou {modelo_kit}.',
                        cracha=colaborador.cracha,
                        ip_origem=ip_origem,
                        id_edital=config.id_edital_ativo,
                    )
            else:
                pendentes_rh.append(registro)
                registrar_log_inscricao(
                    'BYPASS_RH',
                    f'Dependente {nome_filho} enviado para fila RH (sem reserva prévia).',
                    cracha=colaborador.cracha,
                    ip_origem=ip_origem,
                    id_edital=config.id_edital_ativo,
                )

            if eh_transicao_creche:
                registrar_log_inscricao(
                    'CRECHE_SEM_MATRICULA',
                    f'Dependente {nome_filho} inscrito via fluxo D1 (exige comprovante de matrícula no balcão).',
                    cracha=colaborador.cracha,
                    ip_origem=ip_origem,
                    id_edital=config.id_edital_ativo,
                )

        codigo_retirada = None
        if aprovadas:
            retirada = _criar_retirada_dependente(
                colaborador=colaborador,
                inscricoes_aprovadas=aprovadas,
                email=email,
                telefone=telefone,
                id_edital=config.id_edital_ativo,
                campanha=config.campanha_atual,
            )
            codigo_retirada = retirada.codigo_retirada

        db.session.commit()
        return True, 'Inscrição registrada com sucesso.', {
            'codigo_retirada': codigo_retirada,
            'qtd_aprovadas': len(aprovadas),
            'qtd_pendentes_rh': len(pendentes_rh),
            'possui_pendencia_rh': len(pendentes_rh) > 0,
            'alertas_idade': alertas_idade,
        }
    except Exception:
        db.session.rollback()
        raise


def registrar_inscricao_jovem_aprendiz(
    cracha: int,
    email: str,
    telefone: str,
    dados: dict,
    ip_origem: str | None = None,
) -> tuple[bool, str, dict]:
    config = obter_configuracao_campanha()
    if not config.inscricoes_abertas:
        return False, 'As inscrições estão fechadas no momento.', {}

    colaborador = db.session.get(Colaborador, int(cracha))
    if colaborador is None:
        return False, 'Jovem Aprendiz não encontrado.', {}

    situacao = str(colaborador.descricao_situacao or '').strip().upper()
    if situacao in SITUACOES_INVALIDAS or colaborador.data_demissao is not None:
        motivo = colaborador.descricao_situacao or 'DESLIGADO'
        return False, f'Colaborador não elegível ({motivo}).', {}

    if verificar_duplicidade_jovem_aprendiz(colaborador.cracha, config.ciclo_ano):
        return False, f'Já existe uma inscrição ativa para este Jovem Aprendiz no ciclo {config.ciclo_ano}.', {}

    data_nasc = parse_data_nascimento(dados.get('data_nascimento')) or colaborador.data_nascimento
    modelo_kit = str(dados.get('modelo_kit_escolhido', '')).strip()
    status_validacao = str(dados.get('status_validacao', 'PENDENTE_RH')).upper()

    if data_nasc is None or not modelo_kit:
        return False, 'Dados obrigatórios do Jovem Aprendiz ausentes.', {}

    try:
        reservou = False
        if status_validacao == 'APROVADO_IA':
            reservou, erro_reserva = _reservar_unidade_se_necessario(
                modelo_kit,
                config.controlar_estoque_inscricao,
            )
            if erro_reserva:
                db.session.rollback()
                return False, erro_reserva, {}
        else:
            status_validacao = 'PENDENTE_RH'

        registro = InscricaoJovemAprendiz(
            id_edital=config.id_edital_ativo,
            id_colaborador=colaborador.cracha,
            ciclo_ano=config.ciclo_ano,
            campanha=config.campanha_atual,
            nome_jovem=padronizar_texto(colaborador.nome),
            cpf=normalizar_cpf(colaborador.cpf or ''),
            data_nascimento=data_nasc,
            genero=str(dados.get('genero', '')).strip(),
            escolaridade=str(dados.get('escolaridade', '')).strip(),
            ano_escola=str(dados.get('ano_escola', '')).strip(),
            email=email,
            telefone=telefone,
            modelo_kit_escolhido=modelo_kit,
            reservou_estoque=reservou,
            status_validacao=status_validacao,
            motivo_ia=dados.get('motivo_ia'),
            urls_documentos_s3=dados.get('urls_documentos_s3') or [],
            tentativas_validacao=int(dados.get('tentativas_validacao') or 1),
            aceite_ia=bool(dados.get('aceite_ia', False)),
            aceite_lgpd=bool(dados.get('aceite_lgpd', False)),
            aceite_variacao_kit=bool(dados.get('aceite_variacao_kit', False)),
        )
        db.session.add(registro)
        db.session.flush()

        codigo_retirada = None
        if status_validacao == 'APROVADO_IA':
            retirada = _criar_retirada_jovem(
                colaborador=colaborador,
                inscricao=registro,
                email=email,
                telefone=telefone,
                id_edital=config.id_edital_ativo,
                campanha=config.campanha_atual,
            )
            codigo_retirada = retirada.codigo_retirada
            if reservou:
                registrar_log_inscricao('RESERVA_SOBRA', f'Jovem Aprendiz reservou {modelo_kit}.', cracha=colaborador.cracha, ip_origem=ip_origem, id_edital=config.id_edital_ativo)
        else:
            registrar_log_inscricao('BYPASS_RH', 'Jovem Aprendiz enviado para fila RH (sem reserva prévia).', cracha=colaborador.cracha, ip_origem=ip_origem, id_edital=config.id_edital_ativo)

        db.session.commit()
        return True, 'Inscrição de Jovem Aprendiz registrada com sucesso.', {
            'codigo_retirada': codigo_retirada,
            'status_validacao': status_validacao,
            'possui_pendencia_rh': status_validacao == 'PENDENTE_RH',
        }
    except Exception:
        db.session.rollback()
        raise


def aprovar_inscricao_rh(
    tipo_publico: str,
    id_inscricao: int,
    revisor_nome: str,
    modelo_substituto: str | None = None,
    email_destino: str = '',
    telefone_destino: str = '',
) -> tuple[bool, str, dict]:
    config = obter_configuracao_campanha()
    is_jovem = str(tipo_publico).lower().startswith('jovem')
    model_cls = InscricaoJovemAprendiz if is_jovem else InscricaoDependente

    inscricao = db.session.get(model_cls, int(id_inscricao))
    if inscricao is None:
        return False, 'Inscrição não encontrada.', {}
    if inscricao.status_validacao != 'PENDENTE_RH':
        return False, f'Esta inscrição já foi processada ({inscricao.status_validacao}).', {}

    colaborador = db.session.get(Colaborador, inscricao.id_colaborador)
    if colaborador is None:
        return False, 'Colaborador vinculado não encontrado.', {}

    modelo_final = (modelo_substituto or inscricao.modelo_kit_escolhido).strip()

    try:
        reservou, erro_reserva = _reservar_unidade_se_necessario(
            modelo_final,
            config.controlar_estoque_inscricao,
        )
        if erro_reserva:
            db.session.rollback()
            opcoes = listar_modelos_por_escolaridade(inscricao.escolaridade)
            return False, erro_reserva, {'esgotado': True, 'opcoes_disponiveis': opcoes['modelos']}

        inscricao.modelo_kit_escolhido = modelo_final
        inscricao.reservou_estoque = reservou
        inscricao.status_validacao = 'APROVADO_RH'
        inscricao.revisado_por = revisor_nome
        inscricao.revisado_em = datetime.now(timezone.utc)

        if is_jovem:
            retirada = _criar_retirada_jovem(
                colaborador=colaborador,
                inscricao=inscricao,
                email=email_destino or inscricao.email or '',
                telefone=telefone_destino or inscricao.telefone or '',
                id_edital=inscricao.id_edital,
                campanha=inscricao.campanha,
            )
        else:
            retirada = _criar_retirada_dependente(
                colaborador=colaborador,
                inscricoes_aprovadas=[inscricao],
                email=email_destino or inscricao.email or '',
                telefone=telefone_destino or inscricao.telefone or '',
                id_edital=inscricao.id_edital,
                campanha=inscricao.campanha,
            )

        registrar_log_inscricao(
            'APROVACAO_RH',
            f'{tipo_publico} #{inscricao.id_inscricao} aprovado por {revisor_nome}. Modelo: {modelo_final}.',
            cracha=colaborador.cracha,
            id_edital=inscricao.id_edital,
        )
        db.session.commit()
        return True, 'Inscrição aprovada e QR Code gerado com sucesso.', {
            'codigo_retirada': retirada.codigo_retirada,
            'modelo_kit': modelo_final,
            'reservou_estoque': reservou,
        }
    except Exception:
        db.session.rollback()
        raise


def reprovar_inscricao_rh(tipo_publico: str, id_inscricao: int, revisor_nome: str, motivo: str = '') -> tuple[bool, str]:
    is_jovem = str(tipo_publico).lower().startswith('jovem')
    model_cls = InscricaoJovemAprendiz if is_jovem else InscricaoDependente

    inscricao = db.session.get(model_cls, int(id_inscricao))
    if inscricao is None:
        return False, 'Inscrição não encontrada.'
    if inscricao.status_validacao != 'PENDENTE_RH':
        return False, f'Esta inscrição já foi processada ({inscricao.status_validacao}).'

    try:
        inscricao.status_validacao = 'REPROVADO_RH'
        inscricao.motivo_ia = motivo or inscricao.motivo_ia
        inscricao.revisado_por = revisor_nome
        inscricao.revisado_em = datetime.now(timezone.utc)

        registrar_log_inscricao(
            'REPROVACAO_RH',
            f'{tipo_publico} #{inscricao.id_inscricao} reprovado por {revisor_nome}. Motivo: {motivo}',
            cracha=inscricao.id_colaborador,
            id_edital=inscricao.id_edital,
        )
        db.session.commit()
        return True, 'Inscrição reprovada com sucesso (sem impacto no estoque).'
    except Exception:
        db.session.rollback()
        raise