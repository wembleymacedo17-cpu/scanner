from datetime import date, datetime, timezone
import hmac
import os
import re
import time

from sqlalchemy import text

from app.models import (
    db,
    InscricaoDependente,
    InscricaoJovemAprendiz,
    LogSyncColaborador,
    RetiradaDependente,
    RetiradaJovemAprendiz,
)
from app.services.campanha_config_service import obter_configuracao_campanha
from app.services.dtl_service import transacao_dtl

LOCK_ID_SYNC_COLABORADORES = 98245101
TAMANHO_LOTE_INSERT = 1000
SITUACOES_DESLIGAMENTO = ('DESLIGADO', 'APOSENTADORIA P/INVALIDEZ')
DATAS_SENTINELA = {'1900-12-31', '0001-01-01', '1900-01-01'}


def validar_token_sync(token_recebido: str | None) -> tuple[bool, int, str]:
    token_esperado = (os.getenv('SENIOR_SYNC_TOKEN') or '').strip()
    if not token_esperado:
        return False, 503, 'SENIOR_SYNC_TOKEN não configurado no servidor.'
    token_limpo = (token_recebido or '').strip()
    if not token_limpo or not hmac.compare_digest(token_limpo, token_esperado):
        return False, 401, 'Token de sincronização inválido.'
    return True, 200, ''


def _limpar_texto(valor, max_len: int) -> str | None:
    if valor is None:
        return None
    texto = re.sub(r'\s+', ' ', str(valor)).strip()
    if not texto or texto.lower() in ('none', 'null', 'nan'):
        return None
    return texto[:max_len]


def _limpar_cpf(valor) -> str | None:
    if valor is None:
        return None
    digitos = re.sub(r'\D', '', str(valor))
    if not digitos or set(digitos) == {'0'}:
        return None
    if len(digitos) < 11:
        digitos = digitos.zfill(11)
    if len(digitos) != 11 or set(digitos) == {'0'}:
        return None
    return digitos


def _parse_int(valor) -> int | None:
    if valor is None or valor == '':
        return None
    try:
        return int(float(valor))
    except (TypeError, ValueError):
        return None


def _parse_data(valor) -> date | None:
    if valor is None:
        return None
    if isinstance(valor, date) and not isinstance(valor, datetime):
        if valor.isoformat() in DATAS_SENTINELA:
            return None
        return valor
    if isinstance(valor, datetime):
        d = valor.date()
        return None if d.isoformat() in DATAS_SENTINELA else d
    texto = str(valor).strip()
    if not texto or texto.lower() in ('none', 'null', 'nan', 'nat'):
        return None
    parte = texto[:10]
    if parte in DATAS_SENTINELA:
        return None
    for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
        try:
            d = datetime.strptime(parte, fmt).date()
            return None if d.isoformat() in DATAS_SENTINELA else d
        except ValueError:
            continue
    return None


def _eh_desligado(registro: dict) -> bool:
    sit = (registro.get('descricao_situacao') or '').upper()
    return sit in SITUACOES_DESLIGAMENTO or registro.get('data_demissao') is not None


def _normalizar_e_deduplicar(registros_brutos: list[dict]) -> tuple[list[dict], int]:
    melhores: dict[int, tuple[tuple, dict]] = {}
    descartados = 0

    for bruto in registros_brutos:
        if not isinstance(bruto, dict):
            descartados += 1
            continue

        cracha = _parse_int(bruto.get('cracha'))
        nome = _limpar_texto(bruto.get('nome'), 255)
        if not cracha or cracha <= 0 or not nome:
            descartados += 1
            continue

        situacao_raw = _limpar_texto(bruto.get('descricao_situacao'), 100)
        registro = {
            'cracha': cracha,
            'nome': nome,
            'cpf': _limpar_cpf(bruto.get('cpf')),
            'data_nascimento': _parse_data(bruto.get('data_nascimento')),
            'descricao_situacao': situacao_raw.upper() if situacao_raw else None,
            'id_cargo': _parse_int(bruto.get('id_cargo')),
            'titulo_reduzido_cargo': _limpar_texto(bruto.get('titulo_reduzido_cargo'), 255),
            'titulo_centro_custo': _limpar_texto(bruto.get('titulo_centro_custo'), 255),
            'nome_filial': _limpar_texto(bruto.get('nome_filial'), 255),
            'data_demissao': _parse_data(bruto.get('data_demissao')),
        }

        data_adm = _parse_data(bruto.get('data_admissao')) or date.min
        cod_emp = _parse_int(bruto.get('codigo_empresa')) or 0
        prioridade = (0 if _eh_desligado(registro) else 1, data_adm.toordinal(), cod_emp)

        atual = melhores.get(cracha)
        if atual is None or prioridade >= atual[0]:
            melhores[cracha] = (prioridade, registro)

    return [item[1] for item in melhores.values()], descartados


def _registrar_log_erro(
    origem: str,
    executado_por: str | None,
    total_recebido: int,
    duracao_ms: int,
    erro_detalhe: str,
) -> None:
    try:
        with transacao_dtl('log_sync_colaboradores_erro'):
            db.session.add(LogSyncColaborador(
                origem=origem[:40],
                executado_por=(executado_por or '')[:120] or None,
                status='ERRO',
                total_recebido=total_recebido,
                duracao_ms=duracao_ms,
                erro_detalhe=erro_detalhe[:4000],
            ))
    except Exception:
        pass


def executar_sync_colaboradores(
    registros_brutos: list[dict],
    origem: str = 'AGENTE_SENIOR',
    executado_por: str | None = None,
    metadados: dict | None = None,
) -> tuple[bool, str, dict, int]:
    inicio = time.monotonic()
    total_recebido = len(registros_brutos or [])

    if not registros_brutos:
        return False, 'Nenhum registro recebido para sincronização.', {}, 400

    registros_unicos, descartados = _normalizar_e_deduplicar(registros_brutos)
    total_unicos = len(registros_unicos)

    if total_unicos == 0:
        return False, 'Nenhum registro válido encontrado após sanitização.', {}, 400

    try:
        with transacao_dtl('sync_colaboradores_senior') as sessao:
            sessao.execute(text("SET LOCAL statement_timeout = '120000'"))
            lock_ok = sessao.execute(
                text('SELECT pg_try_advisory_xact_lock(:lock_id)'),
                {'lock_id': LOCK_ID_SYNC_COLABORADORES},
            ).scalar()

            if not lock_ok:
                return (
                    False,
                    'Já existe uma sincronização de colaboradores em andamento. Aguarde concluir.',
                    {},
                    409,
                )

            desligados_antes = {
                row[0]
                for row in sessao.execute(
                    text("""
                        SELECT cracha
                        FROM colaboradores
                        WHERE UPPER(TRIM(COALESCE(descricao_situacao, ''))) IN ('DESLIGADO', 'APOSENTADORIA P/INVALIDEZ')
                           OR data_demissao IS NOT NULL
                    """)
                ).fetchall()
            }

            sessao.execute(text("""
                CREATE TEMP TABLE tmp_sync_colaboradores (
                    cracha INTEGER PRIMARY KEY,
                    nome VARCHAR(255) NOT NULL,
                    cpf VARCHAR(11),
                    data_nascimento DATE,
                    descricao_situacao VARCHAR(100),
                    id_cargo INTEGER,
                    titulo_reduzido_cargo VARCHAR(255),
                    titulo_centro_custo VARCHAR(255),
                    nome_filial VARCHAR(255),
                    data_demissao DATE
                ) ON COMMIT DROP
            """))

            sql_stage = text("""
                INSERT INTO tmp_sync_colaboradores (
                    cracha,
                    nome,
                    cpf,
                    data_nascimento,
                    descricao_situacao,
                    id_cargo,
                    titulo_reduzido_cargo,
                    titulo_centro_custo,
                    nome_filial,
                    data_demissao
                ) VALUES (
                    :cracha,
                    :nome,
                    :cpf,
                    :data_nascimento,
                    :descricao_situacao,
                    :id_cargo,
                    :titulo_reduzido_cargo,
                    :titulo_centro_custo,
                    :nome_filial,
                    :data_demissao
                )
            """)

            for idx in range(0, total_unicos, TAMANHO_LOTE_INSERT):
                lote = registros_unicos[idx:idx + TAMANHO_LOTE_INSERT]
                sessao.execute(sql_stage, lote)

            res_upsert = sessao.execute(text("""
                INSERT INTO colaboradores (
                    cracha,
                    nome,
                    cpf,
                    data_nascimento,
                    descricao_situacao,
                    id_cargo,
                    titulo_reduzido_cargo,
                    titulo_centro_custo,
                    nome_filial,
                    data_demissao,
                    atualizado_em
                )
                SELECT
                    cracha,
                    nome,
                    cpf,
                    data_nascimento,
                    descricao_situacao,
                    id_cargo,
                    titulo_reduzido_cargo,
                    titulo_centro_custo,
                    nome_filial,
                    data_demissao,
                    NOW()
                FROM tmp_sync_colaboradores
                ON CONFLICT (cracha) DO UPDATE SET
                    nome = EXCLUDED.nome,
                    cpf = EXCLUDED.cpf,
                    data_nascimento = EXCLUDED.data_nascimento,
                    descricao_situacao = EXCLUDED.descricao_situacao,
                    id_cargo = EXCLUDED.id_cargo,
                    titulo_reduzido_cargo = EXCLUDED.titulo_reduzido_cargo,
                    titulo_centro_custo = EXCLUDED.titulo_centro_custo,
                    nome_filial = EXCLUDED.nome_filial,
                    data_demissao = EXCLUDED.data_demissao,
                    atualizado_em = NOW()
                WHERE (
                    colaboradores.nome,
                    colaboradores.cpf,
                    colaboradores.data_nascimento,
                    colaboradores.descricao_situacao,
                    colaboradores.id_cargo,
                    colaboradores.titulo_reduzido_cargo,
                    colaboradores.titulo_centro_custo,
                    colaboradores.nome_filial,
                    colaboradores.data_demissao
                ) IS DISTINCT FROM (
                    EXCLUDED.nome,
                    EXCLUDED.cpf,
                    EXCLUDED.data_nascimento,
                    EXCLUDED.descricao_situacao,
                    EXCLUDED.id_cargo,
                    EXCLUDED.titulo_reduzido_cargo,
                    EXCLUDED.titulo_centro_custo,
                    EXCLUDED.nome_filial,
                    EXCLUDED.data_demissao
                )
                RETURNING (xmax = 0) AS inserido
            """)).fetchall()

            inseridos = sum(1 for row in res_upsert if row[0])
            atualizados = sum(1 for row in res_upsert if not row[0])
            sem_alteracao = max(0, total_unicos - inseridos - atualizados)

            desligados_depois = {
                row[0]
                for row in sessao.execute(
                    text("""
                        SELECT cracha
                        FROM colaboradores
                        WHERE UPPER(TRIM(COALESCE(descricao_situacao, ''))) IN ('DESLIGADO', 'APOSENTADORIA P/INVALIDEZ')
                           OR data_demissao IS NOT NULL
                    """)
                ).fetchall()
            }
            novos_desligados_lista = sorted(desligados_depois - desligados_antes)
            desligados_com_pendencia = 0

            if novos_desligados_lista:
                config = obter_configuracao_campanha()
                id_edital = config.id_edital_ativo
                crachas_pendentes = set()

                for modelo, campo_status, valores in (
                    (RetiradaDependente, RetiradaDependente.status, None),
                    (RetiradaJovemAprendiz, RetiradaJovemAprendiz.status, None),
                    (InscricaoDependente, InscricaoDependente.status_validacao, ('APROVADO_IA', 'APROVADO_RH', 'PENDENTE_RH')),
                    (InscricaoJovemAprendiz, InscricaoJovemAprendiz.status_validacao, ('APROVADO_IA', 'APROVADO_RH', 'PENDENTE_RH')),
                ):
                    consulta = sessao.query(modelo.id_colaborador).filter(
                        modelo.id_edital == id_edital,
                        modelo.id_colaborador.in_(novos_desligados_lista),
                    )
                    if valores is None:
                        consulta = consulta.filter(campo_status != 'ENTREGUE')
                    else:
                        consulta = consulta.filter(campo_status.in_(valores))
                    crachas_pendentes.update(r[0] for r in consulta.all())

                desligados_com_pendencia = len(crachas_pendentes)

            duracao_ms = int((time.monotonic() - inicio) * 1000)
            meta_final = dict(metadados or {})
            meta_final['descartados'] = descartados

            log_sync = LogSyncColaborador(
                origem=origem[:40],
                executado_por=(executado_por or '')[:120] or None,
                status='SUCESSO',
                total_recebido=total_recebido,
                total_unicos=total_unicos,
                inseridos=inseridos,
                atualizados=atualizados,
                sem_alteracao=sem_alteracao,
                novos_desligados=len(novos_desligados_lista),
                desligados_com_pendencia=desligados_com_pendencia,
                duracao_ms=duracao_ms,
                metadados_json=meta_final,
            )
            sessao.add(log_sync)
            sessao.flush()

            resumo = log_sync.to_dict()

        return True, 'Sincronização de colaboradores concluída com sucesso.', resumo, 200
    except Exception as exc:
        duracao_ms = int((time.monotonic() - inicio) * 1000)
        _registrar_log_erro(origem, executado_por, total_recebido, duracao_ms, str(exc))
        return False, f'Falha ao sincronizar colaboradores: {exc}', {}, 500