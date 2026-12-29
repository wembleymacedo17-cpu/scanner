from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import time

from sqlalchemy.exc import IntegrityError, OperationalError

from app.models import db, ChaveIdempotencia

logger = logging.getLogger(__name__)

PG_CODIGOS_TRANSITORIOS = ('40P01', '55P03', '40001')
MAX_TENTATIVAS_LOCK = 2
BACKOFF_BASE_SEG = 0.2


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def calcular_hash_payload(payload: dict | list | None) -> str:
    serializado = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(serializado.encode('utf-8')).hexdigest()


def _eh_erro_transitorio(exc: BaseException) -> bool:
    orig = getattr(exc, 'orig', None)
    pgcode = getattr(orig, 'pgcode', None) or getattr(exc, 'pgcode', None)
    if pgcode in PG_CODIGOS_TRANSITORIOS:
        return True
    msg = str(exc).lower()
    return any(termo in msg for termo in ('deadlock detected', 'could not obtain lock', 'lock timeout'))


@contextmanager
def transacao_dtl(operacao: str = 'operacao_dtl'):
    """
    Unit of Work explícito (BEGIN ... COMMIT / ROLLBACK).
    Subfunções devem usar apenas db.session.flush().
    """
    try:
        yield db.session
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.warning('DTL rollback em "%s": %s', operacao, exc)
        raise


@contextmanager
def ponto_salvamento(nome: str = 'sp'):
    """
    Cria um SAVEPOINT (BEGIN NESTED).
    Se ocorrer exceção dentro do bloco, reverte apenas até este ponto
    sem abortar a transação principal.
    """
    savepoint = db.session.begin_nested()
    try:
        yield savepoint
        if savepoint.is_active:
            savepoint.commit()
    except Exception as exc:
        if savepoint.is_active:
            savepoint.rollback()
        logger.warning('SAVEPOINT "%s" revertido: %s', nome, exc)
        raise


def executar_com_retry_lock(funcao, *args, max_tentativas: int = MAX_TENTATIVAS_LOCK, **kwargs):
    """
    Reexecuta uma operação transacional apenas quando o PostgreSQL
    retornar erro transitório de deadlock ou lock timeout.
    """
    ultima_exc = None
    for tentativa in range(1, max_tentativas + 1):
        try:
            return funcao(*args, **kwargs)
        except OperationalError as exc:
            db.session.rollback()
            ultima_exc = exc
            if tentativa >= max_tentativas or not _eh_erro_transitorio(exc):
                raise
            time.sleep(BACKOFF_BASE_SEG * (2 ** (tentativa - 1)))
    if ultima_exc is not None:
        raise ultima_exc


def iniciar_chave_idempotencia(
    chave: str | None,
    endpoint: str,
    payload: dict | list | None,
    cracha: int | None = None,
    ttl_horas: int = 24,
) -> tuple[str, dict | None, int | None]:
    """
    Controla reenvios por queda de rede.
    Retorno: (acao, resposta_json, http_status)
      - 'SEM_CHAVE': header ausente; segue fluxo normal
      - 'EXECUTAR': chave nova/falha anterior reservada como PROCESSANDO
      - 'REPLAY': já concluída; devolve resposta original sem reprocessar
      - 'EM_ANDAMENTO': requisição paralela com a mesma chave (HTTP 409)
      - 'CONFLITO_PAYLOAD': mesma chave reutilizada com dados diferentes (HTTP 422)
    """
    chave_limpa = (chave or '').strip()
    if not chave_limpa:
        return 'SEM_CHAVE', None, None

    if len(chave_limpa) > 64:
        return 'CONFLITO_PAYLOAD', {'sucesso': False, 'mensagem': 'Chave de idempotência inválida.'}, 422

    hash_atual = calcular_hash_payload(payload)
    agora = _agora_utc()
    expira = agora + timedelta(hours=ttl_horas)

    registro = db.session.get(ChaveIdempotencia, chave_limpa)
    if registro is not None:
        expirado = registro.expira_em and registro.expira_em.replace(tzinfo=timezone.utc) < agora
        if not expirado:
            if registro.hash_payload != hash_atual or registro.endpoint != endpoint:
                return (
                    'CONFLITO_PAYLOAD',
                    {'sucesso': False, 'mensagem': 'Esta chave de envio já foi usada com outros dados.'},
                    422,
                )
            if registro.status == 'CONCLUIDO':
                return 'REPLAY', registro.resposta_json or {}, registro.http_status or 200
            if registro.status == 'PROCESSANDO':
                return (
                    'EM_ANDAMENTO',
                    {
                        'sucesso': False,
                        'mensagem': 'Sua solicitação já está sendo processada. Aguarde alguns segundos.',
                    },
                    409,
                )

        registro.endpoint = endpoint
        registro.cracha = int(cracha) if cracha is not None else None
        registro.hash_payload = hash_atual
        registro.status = 'PROCESSANDO'
        registro.http_status = None
        registro.resposta_json = None
        registro.atualizado_em = agora
        registro.expira_em = expira
        db.session.commit()
        return 'EXECUTAR', None, None

    novo = ChaveIdempotencia(
        chave=chave_limpa,
        endpoint=endpoint,
        cracha=int(cracha) if cracha is not None else None,
        hash_payload=hash_atual,
        status='PROCESSANDO',
        criado_em=agora,
        atualizado_em=agora,
        expira_em=expira,
    )
    try:
        db.session.add(novo)
        db.session.commit()
        return 'EXECUTAR', None, None
    except IntegrityError:
        db.session.rollback()
        return (
            'EM_ANDAMENTO',
            {'sucesso': False, 'mensagem': 'Sua solicitação já está sendo processada. Aguarde alguns segundos.'},
            409,
        )


def concluir_chave_idempotencia(chave: str | None, http_status: int, resposta_json: dict) -> None:
    chave_limpa = (chave or '').strip()
    if not chave_limpa:
        return
    registro = db.session.get(ChaveIdempotencia, chave_limpa)
    if registro is None:
        return
    registro.status = 'CONCLUIDO'
    registro.http_status = int(http_status)
    registro.resposta_json = resposta_json
    registro.atualizado_em = _agora_utc()
    db.session.commit()


def falhar_chave_idempotencia(chave: str | None, http_status: int = 500, mensagem: str | None = None) -> None:
    chave_limpa = (chave or '').strip()
    if not chave_limpa:
        return
    try:
        db.session.rollback()
        registro = db.session.get(ChaveIdempotencia, chave_limpa)
        if registro is None:
            return
        registro.status = 'FALHOU'
        registro.http_status = int(http_status)
        if mensagem:
            registro.resposta_json = {'sucesso': False, 'mensagem': mensagem}
        registro.atualizado_em = _agora_utc()
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.warning('Falha ao marcar chave de idempotência como FALHOU: %s', exc)